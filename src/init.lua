-- ~/.config/rex/freezer/init_plugin.lua
-- Include from ~/.config/rex/init.lua via:
--   require("freezer.init_plugin")
-- Or copy directly into ~/.config/rex/init.lua.
--
-- Validate: rex config check
-- Reload:   rex config reload

local HOME = assert(os.getenv("HOME"), "HOME environment variable is not set")
local CONFIG_DIR = os.getenv("XDG_CONFIG_HOME") or (HOME .. "/.config")
local DAEMON_LUA = os.getenv("REX_OMP_FREEZER_DAEMON") or (CONFIG_DIR .. "/rex/freezer/daemon.lua")
local STUB_BIN = os.getenv("REX_OMP_FREEZER_STUB") or (HOME .. "/.local/bin/omp-freeze-stub")

local function resolve_rex_cli()
  local env_rex = os.getenv("REX_CLI")
  if env_rex and env_rex ~= "" then return env_rex end
  local candidates = {
    "rex",
    HOME .. "/Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex",
    "/opt/homebrew/bin/rex",
    "/usr/local/bin/rex",
    HOME .. "/.local/bin/rex",
  }
  for _, cand in ipairs(candidates) do
    local r = rex.exec({ cand, "version" }, { timeout = 3 })
    if r and r.ok then return cand end
  end
  return "rex"
end

-- 1. Trust frozen omp stubs across Rex Server restarts so frozen panes stay ~1 MB
--    and never wake dozens of old omp processes on server restart.
rex.set("resume.trust.omp-freeze-stub", {
  command = {
    STUB_BIN,
    "--meta",
    rex.match.under("~/.local/state/rex-omp-freezer"),
  },
})

-- Optional: uncomment to also auto-resume active (unfrozen) omp sessions on Rex restart.
-- rex.set("resume.trust.omp", {
--   command = {
--     "omp",
--     { "--restore", "--resume" },
--     rex.match.under("~/.omp/agent/sessions"),
--   },
--   flags = {
--     ["--cwd"] = { "keep", values = 1 },
--   },
-- })

-- 2. Command Palette Action: Freeze the currently focused omp pane immediately
rex.action{
  name = "omp_freeze_pane",
  title = "Freeze Current omp Pane",
  description = "Capture the screen of the focused omp pane, exit omp cleanly, and replace it with a ~1 MB click-to-resume frozen stub.",
  category = "OMP Freezer",
  keywords = "omp freeze hibernate sleep reclaim memory stub",
  run = function(ctx, _args)
    if not ctx.block_id or not ctx.session_id then
      return { ok = false, error = "no focused pane" }
    end
    local rex_cli = resolve_rex_cli()
    local r, err = rex.exec({
      rex_cli, "do", DAEMON_LUA,
      "session=" .. ctx.session_id,
      "block=" .. ctx.block_id,
      "force=true",
      "once=true",
      "json=true",
      "--all",
    }, { timeout = 30 })
    if not r or not r.ok then
      return { ok = false, error = err or (r and r.stderr) or "freeze failed" }
    end
    local dec = rex.json.decode(r.stdout)
    if not dec then
      return { ok = true }
    end
    if (dec.frozen or 0) == 0 then
      local item = dec.items and dec.items[1]
      if not item then
        return { ok = false, error = "Focused pane is not an active omp session" }
      end
      local why = (item.reasons and #item.reasons > 0) and table.concat(item.reasons, ", ") or "skipped"
      return { ok = false, error = "Cannot freeze omp pane (" .. why .. ")", item = item }
    end
    return { ok = true, frozen = dec.frozen, est_freed_mb = dec.est_freed_mb }
  end,
}

-- 3. Command Palette Action: Pick one or more idle (>=3d) omp panes to freeze
rex.action{
  name = "omp_freeze_idle_pick",
  title = "Freeze Idle omp Panes (3d+)…",
  description = "List idle omp panes (>=3 days, no background tasks) and freeze the selected ones.",
  category = "OMP Freezer",
  keywords = "omp freeze idle reclaim memory picker",
  args = {
    days = "number?",
  },
  run = function(_ctx, args)
    local days = tostring((args and args.days) or 3)
    local rex_cli = resolve_rex_cli()
    local r, err = rex.exec({
      rex_cli, "do", DAEMON_LUA,
      "dry_run=true",
      "once=true",
      "days=" .. days,
      "json=true",
      "--all",
    }, { timeout = 30 })
    if not r or not r.ok then
      return { ok = false, error = err or (r and r.stderr) or "scan failed" }
    end
    local decoded = rex.json.decode(r.stdout)
    local items = {}
    local by_id = {}
    for _, it in ipairs((decoded and decoded.items) or {}) do
      if it.eligible then
        local id = it.block_id
        by_id[id] = it
        items[#items + 1] = {
          id = id,
          title = (it.title ~= "" and it.title) or it.block_id,
          subtitle = string.format("%s · PID %d", it.cwd or "", it.pid or 0),
          detail = string.format("%.1fd · %.0fM", it.idle_days or 0, it.mem_mb or 0),
        }
      end
    end
    if #items == 0 then
      return { ok = true, message = "No eligible idle omp panes found" }
    end
    local chosen, why = rex.ui.pick{
      title = string.format("Select idle omp panes to freeze (%d eligible)", #items),
      items = items,
      multiple = true,
      confirm = "Freeze Selected",
    }
    if not chosen then
      return { ok = false, reason = why }
    end
    local frozen = 0
    for _, bid in ipairs(chosen) do
      local it = by_id[bid]
      if it then
        local fr = rex.exec({
          rex_cli, "do", DAEMON_LUA,
          "session=" .. it.session_id,
          "block=" .. bid,
          "force=true",
          "once=true",
          "--all",
        }, { timeout = 30 })
        if fr and fr.ok then frozen = frozen + 1 end
      end
    end
    return { ok = true, frozen = frozen, requested = #chosen }
  end,
}

-- 4. Command Palette Action: Jump to any currently frozen omp pane (works across all sessions)
rex.action{
  name = "omp_frozen_list",
  title = "Jump to Frozen omp Pane…",
  description = "List all panes across all Rex sessions currently running omp-freeze-stub and focus the selected one.",
  category = "OMP Freezer",
  keywords = "omp frozen list jump resume sleep",
  run = function(_ctx, _args)
    local rex_cli = resolve_rex_cli()
    local r, err = rex.exec({
      rex_cli, "do", DAEMON_LUA,
      "list_frozen=true",
      "once=true",
      "json=true",
      "--all",
    }, { timeout = 20 })
    if not r or not r.ok then
      return { ok = false, error = err or (r and r.stderr) or "list_frozen failed" }
    end
    local dec = rex.json.decode(r.stdout)
    local items = {}
    local target_by_id = {}
    for _, m in ipairs((dec and dec.items) or {}) do
      local id = m.block_id
      target_by_id[id] = { session_id = m.session_id, block_id = id }
      items[#items + 1] = {
        id = id,
        title = (m.title and m.title ~= "" and ("💤 " .. m.title)) or ("💤 " .. id),
        subtitle = m.cwd or "",
        detail = m.freed_mb and string.format("saved %.0fM", m.freed_mb) or "frozen",
      }
    end
    if #items == 0 then
      return { ok = true, message = "No frozen omp panes right now" }
    end
    local picked, why = rex.ui.pick{
      title = string.format("Frozen omp Panes (%d)", #items),
      items = items,
    }
    if not picked then
      return { ok = false, reason = why }
    end
    local t = target_by_id[picked]
    if t then
      rex.session.focus_block{ session_id = t.session_id, block_id = t.block_id }
    end
    return { ok = true, focused = picked }
  end,
}
