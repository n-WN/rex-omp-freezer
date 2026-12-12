/*
 * omp-freeze-stub: ultra-lightweight (~920 KB footprint, 1 thread, 0.0% CPU)
 * frozen pane placeholder for the Rex terminal multiplexer (macOS & Linux).
 *
 * - Renders the captured VT screen snapshot of an idle omp session
 * - Emits OSC 0/2 preserving the original omp title with a sleeping indicator
 * - Emits OSC 7501 (Program Status) state=idle app=omp
 * - Emits OSC 7577 (Program Resume) pointing to itself so Rex restarts stay frozen
 * - Blocks in select() with infinite timeout (zero timers / zero wakeups)
 * - Left-click (not scroll/drag), Enter, Space, or SIGUSR1 -> exec omp --resume
 * - SIGUSR2 -> reload .meta and redraw in place
 * - q / Ctrl-C / Ctrl-D -> clear OSC records/title and exit cleanly back to shell
 */

#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/select.h>
#include <sys/stat.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif

#define MAX_PATH_LEN 4096
#define MAX_TITLE_LEN 512
#define MAX_VT_BYTES (4 * 1024 * 1024)

typedef struct {
    char meta_path[MAX_PATH_LEN];
    char vt_path[MAX_PATH_LEN];
    char session_path[MAX_PATH_LEN];
    char cwd[MAX_PATH_LEN];
    char omp_bin[MAX_PATH_LEN];
    char title[MAX_TITLE_LEN];
    char term_title[MAX_TITLE_LEN];
    char idle_days[64];
    char freed_mb[64];
    char frozen_at[64];
} StubMeta;

static volatile sig_atomic_t g_got_winch = 0;
static volatile sig_atomic_t g_got_wake = 0;
static volatile sig_atomic_t g_got_term = 0;
static volatile sig_atomic_t g_got_reload = 0;

static int g_tty_fd = -1;
static struct termios g_orig_termios;
static bool g_termios_saved = false;

static void on_winch(int sig)  { (void)sig; g_got_winch = 1; }
static void on_wake(int sig)   { (void)sig; g_got_wake = 1; }
static void on_term(int sig)   { (void)sig; g_got_term = 1; }
static void on_reload(int sig) { (void)sig; g_got_reload = 1; }

/* ---- Minimal standalone SHA-256 (FIPS 180-4, zero external dependencies) ---- */

typedef struct {
    uint32_t state[8];
    uint64_t bitlen;
    uint8_t data[64];
    size_t datalen;
} Sha256Ctx;

static inline uint32_t rotr32(uint32_t x, uint32_t n) {
    return (x >> n) | (x << (32 - n));
}

static void sha256_transform(Sha256Ctx *ctx, const uint8_t block[64]) {
    static const uint32_t k[64] = {
        0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u,
        0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
        0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u,
        0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
        0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu,
        0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
        0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u,
        0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
        0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u,
        0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
        0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u,
        0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
        0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u,
        0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
        0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u,
        0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u
    };
    uint32_t m[64];
    for (int i = 0; i < 16; i++) {
        m[i] = ((uint32_t)block[i * 4] << 24) | ((uint32_t)block[i * 4 + 1] << 16) |
               ((uint32_t)block[i * 4 + 2] << 8) | ((uint32_t)block[i * 4 + 3]);
    }
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = rotr32(m[i - 15], 7) ^ rotr32(m[i - 15], 18) ^ (m[i - 15] >> 3);
        uint32_t s1 = rotr32(m[i - 2], 17) ^ rotr32(m[i - 2], 19) ^ (m[i - 2] >> 10);
        m[i] = m[i - 16] + s0 + m[i - 7] + s1;
    }
    uint32_t a = ctx->state[0], b = ctx->state[1], c = ctx->state[2], d = ctx->state[3];
    uint32_t e = ctx->state[4], f = ctx->state[5], g = ctx->state[6], h = ctx->state[7];
    for (int i = 0; i < 64; i++) {
        uint32_t S1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25);
        uint32_t ch = (e & f) ^ ((~e) & g);
        uint32_t t1 = h + S1 + ch + k[i] + m[i];
        uint32_t S0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22);
        uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint32_t t2 = S0 + maj;
        h = g; g = f; f = e; e = d + t1;
        d = c; c = b; b = a; a = t1 + t2;
    }
    ctx->state[0] += a; ctx->state[1] += b; ctx->state[2] += c; ctx->state[3] += d;
    ctx->state[4] += e; ctx->state[5] += f; ctx->state[6] += g; ctx->state[7] += h;
}

static void sha256_hex(const char *data, size_t len, char out_hex[65]) {
    Sha256Ctx ctx;
    ctx.state[0] = 0x6a09e667u; ctx.state[1] = 0xbb67ae85u;
    ctx.state[2] = 0x3c6ef372u; ctx.state[3] = 0xa54ff53au;
    ctx.state[4] = 0x510e527fu; ctx.state[5] = 0x9b05688cu;
    ctx.state[6] = 0x1f83d9abu; ctx.state[7] = 0x5be0cd19u;
    ctx.bitlen = 0;
    ctx.datalen = 0;

    const uint8_t *bytes = (const uint8_t *)data;
    for (size_t i = 0; i < len; i++) {
        ctx.data[ctx.datalen++] = bytes[i];
        if (ctx.datalen == 64) {
            sha256_transform(&ctx, ctx.data);
            ctx.bitlen += 512;
            ctx.datalen = 0;
        }
    }
    size_t i = ctx.datalen;
    ctx.bitlen += (uint64_t)ctx.datalen * 8u;
    ctx.data[i++] = 0x80u;
    if (i > 56) {
        while (i < 64) ctx.data[i++] = 0x00u;
        sha256_transform(&ctx, ctx.data);
        i = 0;
    }
    while (i < 56) ctx.data[i++] = 0x00u;
    for (int j = 7; j >= 0; j--) {
        ctx.data[56 + (7 - j)] = (uint8_t)((ctx.bitlen >> (j * 8)) & 0xFFu);
    }
    sha256_transform(&ctx, ctx.data);

    static const char hex[] = "0123456789abcdef";
    for (int w = 0; w < 8; w++) {
        for (int b = 3; b >= 0; b--) {
            uint8_t byte = (uint8_t)((ctx.state[w] >> (b * 8)) & 0xFFu);
            int idx = (w * 4 + (3 - b)) * 2;
            out_hex[idx]     = hex[(byte >> 4) & 0xFu];
            out_hex[idx + 1] = hex[byte & 0xFu];
        }
    }
    out_hex[64] = '\0';
}

/* ---- Safe I/O & UTF-8 helpers ---- */

static void write_all(int fd, const void *buf, size_t len) {
    const uint8_t *p = (const uint8_t *)buf;
    while (len > 0) {
        ssize_t n = write(fd, p, len);
        if (n < 0) {
            if (errno == EINTR) continue;
            break;
        }
        p += (size_t)n;
        len -= (size_t)n;
    }
}

static void write_str(int fd, const char *s) {
    write_all(fd, s, strlen(s));
}

static size_t read_all(int fd, void *buf, size_t cap) {
    uint8_t *p = (uint8_t *)buf;
    size_t total = 0;
    while (total < cap) {
        ssize_t n = read(fd, p + total, cap - total);
        if (n < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (n == 0) break;
        total += (size_t)n;
    }
    return total;
}

static size_t b64_encode(const uint8_t *in, size_t in_len, char *out, size_t out_cap) {
    static const char tbl[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    size_t j = 0;
    for (size_t i = 0; i < in_len; i += 3) {
        if (j + 5 > out_cap) break;
        uint32_t v = ((uint32_t)in[i]) << 16;
        if (i + 1 < in_len) v |= ((uint32_t)in[i + 1]) << 8;
        if (i + 2 < in_len) v |= (uint32_t)in[i + 2];
        out[j++] = tbl[(v >> 18) & 0x3Fu];
        out[j++] = tbl[(v >> 12) & 0x3Fu];
        out[j++] = (i + 1 < in_len) ? tbl[(v >> 6) & 0x3Fu] : '=';
        out[j++] = (i + 2 < in_len) ? tbl[v & 0x3Fu] : '=';
    }
    if (j < out_cap) out[j] = '\0';
    return j;
}

/* Strip C0 (0x00-0x1F), DEL (0x7F), and UTF-8 C1 (U+0080..U+009F = C2 80..9F). */
static void sanitize_single_line(char *s) {
    unsigned char *r = (unsigned char *)s;
    unsigned char *w = (unsigned char *)s;
    while (*r) {
        if (*r < 0x20 || *r == 0x7F) {
            *w++ = ' ';
            r++;
        } else if (r[0] == 0xC2 && r[1] >= 0x80 && r[1] <= 0x9F) {
            *w++ = ' ';
            r += 2;
        } else {
            *w++ = *r++;
        }
    }
    *w = '\0';
}

/* Copy up to max_bytes of UTF-8 without splitting a multi-byte sequence. */
static void utf8_copy_trunc(char *dst, size_t dst_cap, const char *src, size_t max_bytes) {
    if (dst_cap == 0) return;
    size_t limit = dst_cap - 1;
    if (max_bytes < limit) limit = max_bytes;
    size_t len = strlen(src);
    if (len <= limit) {
        memcpy(dst, src, len + 1);
        return;
    }
    size_t cut = limit;
    /* Back up past any UTF-8 continuation bytes (10xxxxxx). */
    while (cut > 0 && (((unsigned char)src[cut] & 0xC0u) == 0x80u)) {
        cut--;
    }
    memcpy(dst, src, cut);
    dst[cut] = '\0';
}

static bool prefer_chinese(void) {
    const char *ov = getenv("OMP_FREEZER_LANG");
    if (ov && ov[0]) {
        return strncmp(ov, "zh", 2) == 0;
    }
    const char *lang = getenv("LANG");
    if (lang && strncmp(lang, "zh", 2) == 0) {
        return true;
    }
    return false;
}

/* ---- OSC emitters (OSC 0/2 title, OSC 7501 status, OSC 7577 resume) ---- */

static void emit_osc_title(int fd, const StubMeta *m) {
    char display[640];
    if (m->term_title[0]) {
        snprintf(display, sizeof(display), "💤 %s", m->term_title);
    } else if (m->title[0]) {
        snprintf(display, sizeof(display), "💤 π > %s", m->title);
    } else {
        snprintf(display, sizeof(display), "💤 π > omp (frozen)");
    }
    sanitize_single_line(display);

    char seq[768];
    int n = snprintf(seq, sizeof(seq), "\x1b]0;%s\x1b\\\x1b]2;%s\x1b\\", display, display);
    if (n > 0 && (size_t)n < sizeof(seq)) {
        write_all(fd, seq, (size_t)n);
    }
}

static void emit_osc_title_clear(int fd) {
    write_str(fd, "\x1b]0;\x1b\\\x1b]2;\x1b\\");
}

static void emit_osc7501_frozen(int fd, const StubMeta *m) {
    char msg[512];
    if (m->title[0]) {
        snprintf(msg, sizeof(msg), "💤 Frozen (%s) - click or Enter to resume", m->title);
    } else {
        snprintf(msg, sizeof(msg), "💤 Frozen omp session - click or Enter to resume");
    }
    sanitize_single_line(msg);
    char msg_b64[1024];
    b64_encode((const uint8_t *)msg, strlen(msg), msg_b64, sizeof(msg_b64));
    char seq[1280];
    /* Use app=omp so Rex resolves its native block-glyph-omp icon. */
    int n = snprintf(seq, sizeof(seq), "\x1b]7501;state=idle:app=omp:msg=%s\x1b\\", msg_b64);
    if (n > 0 && (size_t)n < sizeof(seq)) {
        write_all(fd, seq, (size_t)n);
    }
}

static void emit_osc7501_clear(int fd) {
    write_str(fd, "\x1b]7501;state=clear\x1b\\");
}

static void emit_osc7577_report(int fd, const char *exe_path, const StubMeta *m, bool clear_only) {
    const char *tok = getenv("OSC7577_TOKEN");
    if (!tok || !tok[0]) return;

    char body[8192];
    long now = (long)time(NULL);
    long pid = (long)getpid();
    int bn = 0;

    if (clear_only) {
        bn = snprintf(body, sizeof(body), "pid=%ld:time=%ld:clear=1", pid, now);
    } else {
        char b_exe[4096], b_flag[32], b_meta[6000], b_cwd[6000];
        b64_encode((const uint8_t *)exe_path, strlen(exe_path), b_exe, sizeof(b_exe));
        b64_encode((const uint8_t *)"--meta", 6, b_flag, sizeof(b_flag));
        b64_encode((const uint8_t *)m->meta_path, strlen(m->meta_path), b_meta, sizeof(b_meta));
        if (m->cwd[0] == '/') {
            b64_encode((const uint8_t *)m->cwd, strlen(m->cwd), b_cwd, sizeof(b_cwd));
            bn = snprintf(body, sizeof(body), "pid=%ld:time=%ld:argv=%s,%s,%s:cwd=%s",
                          pid, now, b_exe, b_flag, b_meta, b_cwd);
        } else {
            bn = snprintf(body, sizeof(body), "pid=%ld:time=%ld:argv=%s,%s,%s",
                          pid, now, b_exe, b_flag, b_meta);
        }
    }
    if (bn <= 0 || (size_t)bn >= sizeof(body)) {
        return; /* Refuse to emit truncated OSC 7577 report */
    }

    size_t body_len = (size_t)bn;
    size_t tok_len = strlen(tok);
    size_t hash_in_len = body_len + 1 + tok_len;
    char *hash_in = (char *)malloc(hash_in_len + 1);
    if (!hash_in) return;
    memcpy(hash_in, body, body_len);
    hash_in[body_len] = ':';
    memcpy(hash_in + body_len + 1, tok, tok_len);
    hash_in[hash_in_len] = '\0';

    char mac[65];
    sha256_hex(hash_in, hash_in_len, mac);
    free(hash_in);

    char seq[8400];
    int sn = snprintf(seq, sizeof(seq), "\x1b]7577;%s:mac=%s\x1b\\", body, mac);
    if (sn > 0 && (size_t)sn < sizeof(seq)) {
        write_all(fd, seq, (size_t)sn);
    }
}

/* ---- Meta loader & screen renderer ---- */

static bool load_meta(const char *path, StubMeta *m) {
    memset(m, 0, sizeof(*m));
    strncpy(m->meta_path, path, sizeof(m->meta_path) - 1);
    strncpy(m->omp_bin, "omp", sizeof(m->omp_bin) - 1);

    FILE *f = fopen(path, "r");
    if (!f) return false;

    char line[4608];
    while (fgets(line, sizeof(line), f)) {
        size_t len = strlen(line);
        while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r')) {
            line[--len] = '\0';
        }
        char *eq = strchr(line, '=');
        if (!eq) continue;
        *eq = '\0';
        const char *k = line;
        const char *v = eq + 1;

        if (strcmp(k, "vt") == 0)                 strncpy(m->vt_path, v, sizeof(m->vt_path) - 1);
        else if (strcmp(k, "session") == 0)       strncpy(m->session_path, v, sizeof(m->session_path) - 1);
        else if (strcmp(k, "cwd") == 0)           strncpy(m->cwd, v, sizeof(m->cwd) - 1);
        else if (strcmp(k, "omp_bin") == 0 && v[0]) strncpy(m->omp_bin, v, sizeof(m->omp_bin) - 1);
        else if (strcmp(k, "title") == 0)         strncpy(m->title, v, sizeof(m->title) - 1);
        else if (strcmp(k, "term_title") == 0)    strncpy(m->term_title, v, sizeof(m->term_title) - 1);
        else if (strcmp(k, "idle_days") == 0)     strncpy(m->idle_days, v, sizeof(m->idle_days) - 1);
        else if (strcmp(k, "freed_mb") == 0)      strncpy(m->freed_mb, v, sizeof(m->freed_mb) - 1);
        else if (strcmp(k, "frozen_at") == 0)     strncpy(m->frozen_at, v, sizeof(m->frozen_at) - 1);
    }
    fclose(f);
    return m->session_path[0] != '\0';
}

static void render_frozen_screen(int fd, const StubMeta *m) {
    /* Enter alt screen, clear, home, reset style */
    write_str(fd, "\x1b[?1049h\x1b[0m\x1b[2J\x1b[H");

    /* Draw saved VT snapshot if present */
    if (m->vt_path[0]) {
        int vfd = open(m->vt_path, O_RDONLY);
        if (vfd >= 0) {
            struct stat st;
            if (fstat(vfd, &st) == 0 && st.st_size > 0 && st.st_size < MAX_VT_BYTES) {
                char *buf = (char *)malloc((size_t)st.st_size);
                if (buf) {
                    size_t r = read_all(vfd, buf, (size_t)st.st_size);
                    if (r > 0) {
                        write_all(fd, buf, r);
                    }
                    free(buf);
                }
            }
            close(vfd);
        }
    }

    /* Build single-line non-wrapping top frozen banner */
    bool zh = prefer_chinese();
    char info[256] = "";
    if (m->idle_days[0] && m->freed_mb[0]) {
        if (zh) snprintf(info, sizeof(info), " · 闲置 %s 天 · 已释放 %s MB", m->idle_days, m->freed_mb);
        else    snprintf(info, sizeof(info), " · idle %sd · freed %s MB", m->idle_days, m->freed_mb);
    } else if (m->freed_mb[0]) {
        if (zh) snprintf(info, sizeof(info), " · 已释放 %s MB", m->freed_mb);
        else    snprintf(info, sizeof(info), " · freed %s MB", m->freed_mb);
    }

    char clean_t[96] = "";
    char short_title[128] = "";
    if (m->title[0]) {
        utf8_copy_trunc(clean_t, sizeof(clean_t), m->title, 72);
        sanitize_single_line(clean_t);
        snprintf(short_title, sizeof(short_title), " · %s", clean_t);
    }

    const char *hint = zh ? "│ 单击/Enter恢复 · q退出" : "│ click/Enter to resume · q shell";

    char banner[1024];
    int n = snprintf(
        banner, sizeof(banner),
        "\x1b[?7l\x1b[1;1H\x1b[0m\x1b[48;5;24m\x1b[38;5;231m\x1b[1m"
        " ❄ FROZEN omp%s "
        "\x1b[0m\x1b[48;5;24m\x1b[38;5;159m"
        "%s%s"
        "\x1b[K\x1b[0m\x1b[?7h",
        info, hint, short_title
    );
    if (n > 0 && (size_t)n < sizeof(banner)) {
        write_all(fd, banner, (size_t)n);
    }

    /* Hide cursor + enable normal button & SGR extended mouse reporting (no motion tracking) */
    write_str(fd, "\x1b[?25l\x1b[?1000h\x1b[?1006h");
}

static void restore_terminal(int fd) {
    if (fd >= 0) {
        write_str(fd, "\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[0m\x1b[?1049l");
    }
    if (g_termios_saved && fd >= 0) {
        tcsetattr(fd, TCSANOW, &g_orig_termios);
        g_termios_saved = false;
    }
}

static bool enter_raw_mode(int fd) {
    if (tcgetattr(fd, &g_orig_termios) != 0) return false;
    g_termios_saved = true;
    struct termios raw = g_orig_termios;
    raw.c_iflag &= ~(unsigned long)(ICRNL | IXON | BRKINT | INPCK | ISTRIP);
    /* Keep OPOST enabled so VT snapshot newlines map cleanly to CRLF */
    raw.c_lflag &= ~(unsigned long)(ECHO | ICANON | IEXTEN | ISIG);
    raw.c_cflag |= (unsigned long)(CS8);
    raw.c_cc[VMIN] = 1;
    raw.c_cc[VTIME] = 0;
    return tcsetattr(fd, TCSANOW, &raw) == 0;
}

static void get_self_exe(const char *argv0, char out[MAX_PATH_LEN]) {
#ifdef __APPLE__
    uint32_t sz = MAX_PATH_LEN;
    char raw[MAX_PATH_LEN];
    if (_NSGetExecutablePath(raw, &sz) == 0) {
        if (realpath(raw, out) != NULL) return;
        strncpy(out, raw, MAX_PATH_LEN - 1);
        out[MAX_PATH_LEN - 1] = '\0';
        return;
    }
#else
    ssize_t len = readlink("/proc/self/exe", out, MAX_PATH_LEN - 1);
    if (len > 0) {
        out[len] = '\0';
        return;
    }
#endif
    if (realpath(argv0, out) != NULL) return;
    strncpy(out, argv0, MAX_PATH_LEN - 1);
    out[MAX_PATH_LEN - 1] = '\0';
}

int main(int argc, char **argv) {
    const char *meta_arg = NULL;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--meta") == 0 && i + 1 < argc) {
            meta_arg = argv[++i];
        } else if (strcmp(argv[i], "--self-test-sha256") == 0 && i + 1 < argc) {
            char hex[65];
            sha256_hex(argv[i + 1], strlen(argv[i + 1]), hex);
            printf("%s\n", hex);
            return 0;
        } else if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
            fprintf(stderr, "Usage: %s --meta <path-to-meta-file>\n", argv[0]);
            return 0;
        }
    }
    if (!meta_arg) {
        fprintf(stderr, "omp-freeze-stub: missing --meta <path>\n");
        return 2;
    }

    char meta_real[MAX_PATH_LEN];
    if (realpath(meta_arg, meta_real) == NULL) {
        strncpy(meta_real, meta_arg, sizeof(meta_real) - 1);
        meta_real[sizeof(meta_real) - 1] = '\0';
    }

    StubMeta meta;
    if (!load_meta(meta_real, &meta)) {
        fprintf(stderr, "omp-freeze-stub: failed to load meta file: %s\n", meta_real);
        return 1;
    }

    if (isatty(STDIN_FILENO)) {
        g_tty_fd = STDIN_FILENO;
    } else {
        g_tty_fd = open("/dev/tty", O_RDWR);
        if (g_tty_fd < 0) {
            g_tty_fd = STDIN_FILENO;
        }
    }

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_winch;
    sigaction(SIGWINCH, &sa, NULL);
    sa.sa_handler = on_wake;
    sigaction(SIGUSR1, &sa, NULL);
    sa.sa_handler = on_term;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);
    sa.sa_handler = on_reload;
    sigaction(SIGUSR2, &sa, NULL);

    char exe_path[MAX_PATH_LEN];
    get_self_exe(argv[0], exe_path);

    if (meta.cwd[0] == '/') {
        (void)chdir(meta.cwd);
    }

    enter_raw_mode(g_tty_fd);
    render_frozen_screen(g_tty_fd, &meta);
    emit_osc_title(g_tty_fd, &meta);
    emit_osc7501_frozen(g_tty_fd, &meta);
    emit_osc7577_report(g_tty_fd, exe_path, &meta, false);

    /* Input parser state for SGR mouse: ESC [ < Cb ; Cx ; Cy (M|m) */
    enum { ST_NORMAL, ST_ESC, ST_CSI, ST_SGR } st = ST_NORMAL;
    char sgr_buf[64];
    size_t sgr_len = 0;
    bool mouse_down = false;
    int down_x = -1, down_y = -1;

    bool should_resume = false;
    bool user_quit = false;

    while (!should_resume && !user_quit && !g_got_term) {
        if (g_got_reload) {
            g_got_reload = 0;
            load_meta(meta_real, &meta);
            render_frozen_screen(g_tty_fd, &meta);
            emit_osc_title(g_tty_fd, &meta);
            emit_osc7501_frozen(g_tty_fd, &meta);
        }
        if (g_got_winch) {
            g_got_winch = 0;
            render_frozen_screen(g_tty_fd, &meta);
            emit_osc_title(g_tty_fd, &meta);
        }
        if (g_got_wake) {
            g_got_wake = 0;
            should_resume = true;
            break;
        }

        fd_set rfds;
        FD_ZERO(&rfds);
        FD_SET(g_tty_fd, &rfds);

        /* Infinite sleep in select(): 0 timers, 0 wakeups, 0% CPU */
        int sr = select(g_tty_fd + 1, &rfds, NULL, NULL, NULL);
        if (sr < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (sr == 0 || !FD_ISSET(g_tty_fd, &rfds)) {
            continue;
        }

        unsigned char buf[128];
        ssize_t n = read(g_tty_fd, buf, sizeof(buf));
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            g_got_term = 1;
            break;
        }

        for (ssize_t i = 0; i < n; i++) {
            unsigned char c = buf[i];
            if (st == ST_NORMAL) {
                if (c == 0x1b) {
                    st = ST_ESC;
                } else if (c == '\r' || c == '\n' || c == ' ') {
                    should_resume = true;
                    break;
                } else if (c == 'q' || c == 'Q' || c == 0x03 || c == 0x04) {
                    user_quit = true;
                    break;
                }
            } else if (st == ST_ESC) {
                if (c == '[') {
                    st = ST_CSI;
                } else {
                    st = ST_NORMAL;
                }
            } else if (st == ST_CSI) {
                if (c == '<') {
                    st = ST_SGR;
                    sgr_len = 0;
                } else if (c >= 0x40 && c <= 0x7E) {
                    st = ST_NORMAL;
                }
            } else if (st == ST_SGR) {
                if (c == 'M' || c == 'm') {
                    sgr_buf[sgr_len] = '\0';
                    int cb = -1, cx = -1, cy = -1;
                    if (sscanf(sgr_buf, "%d;%d;%d", &cb, &cx, &cy) == 3) {
                        bool is_wheel = (cb & 64) != 0;
                        bool is_motion = (cb & 32) != 0;
                        int btn = cb & 3;
                        if (!is_wheel && !is_motion) {
                            if (c == 'M' && btn == 0) {
                                mouse_down = true;
                                down_x = cx;
                                down_y = cy;
                            } else if (c == 'm' && mouse_down) {
                                mouse_down = false;
                                int dx = cx - down_x; if (dx < 0) dx = -dx;
                                int dy = cy - down_y; if (dy < 0) dy = -dy;
                                if (dx <= 2 && dy <= 1) {
                                    should_resume = true;
                                    break;
                                }
                            }
                        }
                    }
                    st = ST_NORMAL;
                } else if (sgr_len + 1 < sizeof(sgr_buf) && ((c >= '0' && c <= '9') || c == ';')) {
                    sgr_buf[sgr_len++] = (char)c;
                } else {
                    st = ST_NORMAL;
                }
            }
        }
    }

    restore_terminal(g_tty_fd);

    if (g_got_term) {
        /* Per OSC 7577 spec: do NOT clear record on SIGHUP/SIGTERM/PTY loss */
        return 0;
    }

    if (user_quit) {
        emit_osc_title_clear(g_tty_fd);
        emit_osc7501_clear(g_tty_fd);
        emit_osc7577_report(g_tty_fd, exe_path, &meta, true);
        if (g_tty_fd != STDIN_FILENO) close(g_tty_fd);
        return 0;
    }

    if (should_resume) {
        emit_osc7501_clear(g_tty_fd);
        write_str(g_tty_fd, "\x1b[2J\x1b[H▶ Resuming omp session...\r\n");
        if (g_tty_fd != STDIN_FILENO) close(g_tty_fd);

        /* Keep OSC7577_TOKEN in environment so exec'd omp can immediately report itself. */
        if (meta.cwd[0] == '/') {
            (void)chdir(meta.cwd);
        }
        char *new_argv[6];
        int k = 0;
        new_argv[k++] = meta.omp_bin;
        new_argv[k++] = "--resume";
        new_argv[k++] = meta.session_path;
        if (meta.cwd[0] == '/') {
            new_argv[k++] = "--cwd";
            new_argv[k++] = meta.cwd;
        }
        new_argv[k] = NULL;

        if (strchr(meta.omp_bin, '/') != NULL) {
            execv(meta.omp_bin, new_argv);
        } else {
            execvp(meta.omp_bin, new_argv);
        }
        fprintf(stderr, "omp-freeze-stub: exec(%s) failed: %s\n", meta.omp_bin, strerror(errno));
        return 127;
    }

    if (g_tty_fd != STDIN_FILENO) close(g_tty_fd);
    return 0;
}
