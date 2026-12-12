-- rex-omp-freezer daemon & CLI controller
--
-- Usage:
--   rex do ~/.config/rex/freezer/daemon.lua dry_run=true once=true days=3 --all
--   rex do ~/.config/rex/freezer/daemon.lua once=true days=3 --all
--   rex do ~/.config/rex/freezer/daemon.lua block=<block_id> force=true once=true --all
--   rex do ~/.config/rex/freezer/daemon.lua list_frozen=true once=true json=true --all
--   rex do ~/.config/rex/freezer/daemon.lua days=3 interval=300 --all

local HOME = assert(os.getenv("HOME"), "HOME environment variable is not set")
local CONFIG_DIR = os.getenv("XDG_CONFIG_HOME") or (HOME .. "/.config")
local STATE_DIR = os.getenv("REX_OMP_FREEZER_STATE_DIR") or (HOME .. "/.local/state/rex-omp-freezer")
local INSPECTOR = os.getenv("REX_OMP_FREEZER_INSPECTOR") or (CONFIG_DIR .. "/rex/freezer/inspect_omp.py")
local STUB_BIN = os.getenv("REX_OMP_FREEZER_STUB") or (HOME .. "/.local/bin/omp-freeze-stub")
local TERMINAL = "com.superlogical.terminal"

local function resolve_python()
  local env_py = os.getenv("REX_OMP_FREEZER_PYTHON")
  if env_py and env_py ~= "" then return env_py end
  for _, cand in ipairs({ "python3", "/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3" }) do
    local r = rex.exec({ cand, "--version" }, { timeout = 3 })
    if r and r.ok then return cand end
  end
  return "python3"
end

local PYTHON_BIN = resolve_python()

local function as_bool(v, default)
  if v == nil then return default end
  if type(v) == "boolean" then return v end
  if type(v) == "string" then
    local l = string.lower(v)
    return (l == "true" or l == "1" or l == "yes")
  end
  if type(v) == "number" then return v ~= 0 end
  return default
end

local a = rex.args or {}
local opts = {
  dry_run = as_bool(a.dry_run, false),
  once = as_bool(a.once, false),
  force = as_bool(a.force, false) or as_bool(a.unsafe_force, false),
  unsafe_force = as_bool(a.unsafe_force, false),
  keep_scrollback = as_bool(a.keep_scrollback, false),
  list_frozen = as_bool(a.list_frozen, false),
  days = tonumber(a.days) or 3.0,
  grace_mins = tonumber(a.grace_mins) or 30.0,
  interval = tonumber(a.interval) or 300,
  gc_days = tonumber(a.gc_days) or 7.0,
  target_block = a.block,
  target_session = a.session,
  json_out = as_bool(a.json, false),
}

local function log_info(msg)
  if not opts.json_out then
    rex.log("info", "[omp-freezer] " .. msg)
  end
end

local function log_warn(msg)
  if not opts.json_out then
    rex.log("warn", "[omp-freezer] " .. msg)
  end
end

local function term_call(session_id, block_id, method, method_args)
  local call_args = {
    session_id = session_id,
    block_id = block_id,
  }
  if method_args then
    for k, v in pairs(method_args) do
      call_args[k] = v
    end
  end
  return rex.block.call(TERMINAL, method, call_args)
end

local function capture_active_vt(session_id, block_id)
  local res, err = term_call(session_id, block_id, "format", {
    format = "vt",
    area = { from = { tag = "active", x = 0, y = 0 } },
    extra_style = true,
    extra_palette = true,
    max_bytes = 524288,
  })
  if not res then
    return nil, err
  end
  local chunks = { res.content or "" }
  local blob_id = res.id
  local offset = #(res.content or "")
  while blob_id and not res.eof do
    local bres, berr = term_call(session_id, block_id, "blob_read", {
      id = blob_id,
      offset = offset,
      max_bytes = 524288,
    })
    if not bres then
      return nil, berr
    end
    local c = bres.content or ""
    if #c == 0 then break end
    chunks[#chunks + 1] = c
    offset = offset + #c
    if bres.eof then break end
  end
  return table.concat(chunks), nil
end

local attached_sessions = {}

local function ensure_attached(sid)
  if attached_sessions[sid] then
    return true
  end
  local _, err = rex.session.attach{ session_id = sid }
  if not err then
    attached_sessions[sid] = true
    return true
  end
  if tostring(err):find("already") then
    attached_sessions[sid] = true
    return true
  end
  return false, err
end

local function safe_id(s)
  return string.gsub(s, "[^A-Za-z0-9_.-]", "_")
end

-- Atomic cross-process per-block lock using mkdir (POSIX atomic)
local function acquire_block_lock(block_id)
  rex.exec({ "mkdir", "-p", STATE_DIR }, { timeout = 5 })
  local lock_dir = STATE_DIR .. "/.lock." .. safe_id(block_id)
  local r = rex.exec({ "mkdir", lock_dir }, { timeout = 5 })
  if r and r.ok then
    return lock_dir
  end
  return nil
end

local function release_block_lock(lock_dir)
  if lock_dir then
    rex.exec({ "rmdir", lock_dir }, { timeout = 5 })
  end
end

local function collect_blocks()
  local sess_res, serr = rex.call("session.list")
  if not sess_res then
    log_warn("session.list failed: " .. tostring(serr))
    return {}, {}
  end

  local sessions = sess_res.sessions or {}
  local omp_candidates = {}
  local frozen_blocks = {}

  for _, s in ipairs(sessions) do
    local sid = s.session_id
    if not opts.target_session or opts.target_session == sid then
      ensure_attached(sid)
      local view, verr = rex.session.view{ session_id = sid }
      if not view and verr and tostring(verr):find("not attached") then
        attached_sessions[sid] = nil
        ensure_attached(sid)
        view, verr = rex.session.view{ session_id = sid }
      end
      if view then
        local active_wid = view.active_window_id
        for _, w in ipairs(view.windows or {}) do
          local wid = w.window_id
          local wlabel = w.label or ""
          local focused_bid = w.focused_block_id
          for _, layer in ipairs(w.layers or {}) do
            for _, blk in ipairs(layer.blocks or {}) do
              local bid = blk.block_id
              if blk.creator_name == TERMINAL and (not opts.target_block or opts.target_block == bid) then
                local proc = term_call(sid, bid, "process", {})
                local fg = proc and proc.foreground
                if fg and fg.name == "omp-freeze-stub" then
                  frozen_blocks[#frozen_blocks + 1] = {
                    session_id = sid,
                    window_id = wid,
                    window_label = wlabel,
                    block_id = bid,
                    pid = fg.pid,
                    cwd = fg.cwd or "",
                  }
                elseif fg and fg.name == "omp" and not opts.list_frozen then
                  local resume_res = term_call(sid, bid, "program_resume_records", {})
                  local chosen_cmd = nil
                  if resume_res and resume_res.records then
                    for _, r in ipairs(resume_res.records) do
                      if r.chosen or not chosen_cmd then
                        chosen_cmd = r.command
                      end
                    end
                  end
                  local status_res = term_call(sid, bid, "program_status", {})
                  local ports_res = term_call(sid, bid, "ports", {})
                  local title_res = term_call(sid, bid, "title", {})
                  local is_focused = (wid == active_wid) and (bid == focused_bid)

                  omp_candidates[#omp_candidates + 1] = {
                    session_id = sid,
                    window_id = wid,
                    window_label = wlabel,
                    block_id = bid,
                    pid = fg.pid,
                    cwd = fg.cwd,
                    term_title = (title_res and title_res.title) or "",
                    ancestors = proc.ancestors or {},
                    resume_command = chosen_cmd,
                    status_records = (status_res and status_res.records) or {},
                    ports = (ports_res and ports_res.ports) or {},
                    focused = is_focused,
                  }
                end
              end
            end
          end
        end
      else
        log_warn("session.view failed for " .. tostring(sid) .. ": " .. tostring(verr))
      end
    end
  end

  return omp_candidates, frozen_blocks
end

local function inspect_candidates(candidates)
  if #candidates == 0 then
    return {}
  end
  local stdin_json, jerr = rex.json.encode(candidates)
  if not stdin_json then
    log_warn("json.encode failed: " .. tostring(jerr))
    return {}
  end

  local argv = {
    PYTHON_BIN, INSPECTOR, "check-batch",
    "--days", tostring(opts.days),
    "--grace-mins", tostring(opts.grace_mins),
  }
  if opts.force then argv[#argv + 1] = "--force" end
  if opts.unsafe_force then argv[#argv + 1] = "--unsafe-force" end

  local r, err = rex.exec(argv, { stdin = stdin_json, timeout = 30 })
  if not r or not r.ok then
    log_warn("inspect_omp.py check-batch failed: " .. tostring(err or (r and r.stderr)))
    return {}
  end
  local decoded, derr = rex.json.decode(r.stdout)
  if not decoded then
    log_warn("json.decode failed: " .. tostring(derr))
    return {}
  end
  return decoded.results or {}
end

local function shell_single_quote(s)
  return "'" .. string.gsub(s, "'", "'\\''") .. "'"
end

local function freeze_one(item)
  local sid = item.session_id
  local bid = item.block_id
  local pid = item.pid

  local lock_dir = acquire_block_lock(bid)
  if not lock_dir then
    log_warn("skip " .. bid .. ": freeze already in progress")
    return false, "locked"
  end

  local function finish(ok, reason)
    release_block_lock(lock_dir)
    return ok, reason
  end

  -- Step 1: Re-verify foreground is still the exact same omp PID
  local proc = term_call(sid, bid, "process", {})
  if not proc or not proc.foreground or proc.foreground.name ~= "omp" or proc.foreground.pid ~= pid then
    log_warn("skip " .. bid .. ": process changed before freeze")
    return finish(false, "process_changed")
  end

  -- Step 2: Capture active screen VT snapshot
  local vt_content, verr = capture_active_vt(sid, bid)
  if not vt_content then
    log_warn("format(vt) failed for " .. bid .. ": " .. tostring(verr))
    vt_content = ""
  end

  -- Step 3: Persist .vt + .meta + .json state atomically (0600)
  local write_payload = rex.json.encode({
    block_id = bid,
    session_id = sid,
    window_id = item.window_id,
    window_label = item.window_label,
    omp_session_id = item.omp_session_id,
    session_path = item.session_path,
    cwd = item.cwd,
    omp_bin = item.omp_bin,
    title = item.title,
    term_title = item.term_title,
    idle_days = item.idle_days,
    mem_mb = item.mem_mb,
    vt_content = vt_content,
  })
  local wr, werr = rex.exec({ PYTHON_BIN, INSPECTOR, "write-state" }, { stdin = write_payload, timeout = 10 })
  if not wr or not wr.ok then
    log_warn("write-state failed for " .. bid .. ": " .. tostring(werr or (wr and wr.stderr)))
    return finish(false, "write_state_failed")
  end
  local winfo = rex.json.decode(wr.stdout)
  if not winfo or not winfo.meta_path then
    return finish(false, "bad_write_state")
  end

  -- Step 4: Gracefully SIGTERM omp (verified by PID & comm)
  local sr, serr = rex.exec({ PYTHON_BIN, INSPECTOR, "stop-pid", tostring(pid) }, { timeout = 5 })
  if not sr or not sr.ok then
    log_warn("stop-pid failed for " .. tostring(pid) .. ": " .. tostring(serr))
    return finish(false, "stop_failed")
  end
  local sres = rex.json.decode(sr.stdout)
  if not sres or not sres.ok then
    log_warn("stop-pid refused: " .. tostring(sres and sres.error))
    return finish(false, "stop_refused")
  end

  -- Step 5: Wait up to 6s for omp to exit back to parent shell
  local exited = false
  for _ = 1, 30 do
    rex.sleep(0.2)
    local p2 = term_call(sid, bid, "process", {})
    if not p2 or not p2.foreground or p2.foreground.pid ~= pid then
      exited = true
      break
    end
  end
  if not exited then
    log_warn("omp pid " .. tostring(pid) .. " did not exit in 6s; aborting stub launch")
    return finish(false, "exit_timeout")
  end

  rex.sleep(0.25)

  -- Step 6: Clear old scrollback buffer to free Rex Server RAM (unless keep_scrollback=true)
  if not opts.keep_scrollback then
    term_call(sid, bid, "reset", {})
  end

  -- Step 7: Launch omp-freeze-stub in the same shell (leading space keeps fish/zsh history clean)
  local cmd_line = " " .. shell_single_quote(STUB_BIN) .. " --meta " .. shell_single_quote(winfo.meta_path) .. "\r"
  local _, write_err = term_call(sid, bid, "write", { data = cmd_line })
  if write_err then
    log_warn("terminal.write failed for " .. bid .. ": " .. tostring(write_err))
    return finish(false, "write_failed")
  end

  rex.sleep(0.35)
  local p3 = term_call(sid, bid, "process", {})
  local fg_name = (p3 and p3.foreground and p3.foreground.name) or "?"
  log_info(string.format(
    "FROZEN block=%s pid=%d (%.1fMB, idle %.1fd) -> fg=%s | %s",
    bid, pid, item.mem_mb or 0, item.idle_days or 0, fg_name, item.title or ""
  ))
  return finish(true, nil)
end

local function run_list_frozen()
  local _, frozen_blocks = collect_blocks()
  local r = rex.exec({ PYTHON_BIN, INSPECTOR, "list-frozen" }, { timeout = 10 })
  local meta_by_bid = {}
  if r and r.ok then
    local dec = rex.json.decode(r.stdout)
    for _, it in ipairs((dec and dec.items) or {}) do
      if it.block_id then meta_by_bid[it.block_id] = it end
    end
  end

  local enriched = {}
  for _, fb in ipairs(frozen_blocks) do
    local m = meta_by_bid[fb.block_id] or {}
    enriched[#enriched + 1] = {
      session_id = fb.session_id,
      window_id = fb.window_id,
      window_label = fb.window_label,
      block_id = fb.block_id,
      pid = fb.pid,
      cwd = m.cwd or fb.cwd,
      title = m.title or "",
      term_title = m.term_title or "",
      idle_days = m.idle_days,
      freed_mb = m.freed_mb,
      frozen_at = m.frozen_at or "",
    }
  end
  if opts.json_out then
    print(rex.json.encode({ items = enriched }))
  else
    log_info(string.format("Currently frozen omp panes: %d", #enriched))
    for _, it in ipairs(enriched) do
      log_info(string.format("  %s (%s) | %s", it.block_id, it.cwd, it.title))
    end
  end
end

local function run_gc(active_frozen_ids)
  if opts.dry_run or opts.target_block or opts.target_session then
    return
  end
  local payload = rex.json.encode({ active_blocks = active_frozen_ids })
  local r = rex.exec({ PYTHON_BIN, INSPECTOR, "gc-state", "--max-age-days", tostring(opts.gc_days) }, {
    stdin = payload,
    timeout = 10,
  })
  if r and r.ok then
    local dec = rex.json.decode(r.stdout)
    if dec and (dec.removed or 0) > 0 then
      log_info(string.format("GC removed %d orphaned state file(s) older than %.0fd", dec.removed, opts.gc_days))
    end
  end
end

local function run_scan()
  local candidates, frozen_blocks = collect_blocks()
  local evaluated = inspect_candidates(candidates)

  local eligible_count = 0
  local frozen_count = 0
  local freed_mb = 0.0
  local skipped_count = 0
  local active_frozen_ids = {}
  for _, fb in ipairs(frozen_blocks) do
    active_frozen_ids[#active_frozen_ids + 1] = fb.block_id
  end

  for _, item in ipairs(evaluated) do
    if item.eligible then
      eligible_count = eligible_count + 1
      if opts.dry_run then
        freed_mb = freed_mb + (item.mem_mb or 0)
        log_info(string.format(
          "[DRY-RUN] WOULD FREEZE pid=%d block=%s mem=%.0fM idle=%.1fd | %s",
          item.pid, item.block_id, item.mem_mb or 0, item.idle_days or 0, item.title or ""
        ))
      else
        local ok = freeze_one(item)
        if ok then
          frozen_count = frozen_count + 1
          freed_mb = freed_mb + (item.mem_mb or 0)
          active_frozen_ids[#active_frozen_ids + 1] = item.block_id
        end
      end
    else
      skipped_count = skipped_count + 1
    end
  end

  run_gc(active_frozen_ids)

  local summary = {
    dry_run = opts.dry_run,
    total_omp = #evaluated,
    eligible = eligible_count,
    frozen = frozen_count,
    skipped = skipped_count,
    est_freed_mb = freed_mb,
    items = evaluated,
  }

  if opts.json_out then
    print(rex.json.encode(summary))
  else
    log_info(string.format(
      "Scan complete: total=%d eligible=%d frozen=%d skipped=%d est_freed=%.1fMB (dry_run=%s, days>=%.1f)",
      #evaluated, eligible_count, frozen_count, skipped_count, freed_mb, tostring(opts.dry_run), opts.days
    ))
  end
end

if opts.list_frozen then
  run_list_frozen()
  return nil
end

run_scan()

if opts.once then
  return nil
else
  log_info(string.format("Daemon active: scanning every %ds (threshold >= %.1f days, dry_run=%s)", opts.interval, opts.days, tostring(opts.dry_run)))
  rex.on("session_destroyed", function(_ctx, ev)
    if ev and ev.session_id then
      attached_sessions[ev.session_id] = nil
    end
  end)
  rex.every(opts.interval, function()
    run_scan()
  end)
end
