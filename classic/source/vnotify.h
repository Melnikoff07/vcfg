// vnotify.h - short on-screen notifications for basic debugging ("VCFG: ИЩУ ВЕКТОРЫ" / "VCFG: НАШЁЛ ВЕКТОРЫ").
// Any thread (the game's submit / flip thread too) only queues an event: vn_event / vn_event_s take a try-lock, copy at
// most VN_LEN bytes and return; nothing blocks, a contended or full queue drops the event (counted). The IO thread
// (main.c io_thread) sends at most one message per VN_GAP_US with vn_io_tick -> sceKernelSendNotificationRequest; the
// game's render / flip thread never calls the system. Flag: /data/bb_probe/notify containing "off" = nothing is sent
// (default on). The texts (English, ASCII since 054a22b beta2; no second language on screen) are only in vnotify.c.
// FG gate (betafix A): the vector-search kinds (vn_fg_kind) describe frame generation, so they are said only while FG is
// live. The plugin calls vn_fg_hold() when the frame-120 decision is still ahead (they are held, not queued) and
// vn_fg_decide() from the IO thread with the same state that decides FG (main.c fg_live_now): 1 releases the held ones,
// 0 drops them and purges the queued ones. Without vn_fg_hold the gate is open (legacy).
#pragma once
#include <stdint.h>
#include <stddef.h>

enum {
    VN_INERT_LOWMEM = 0, VN_INERT_FORMAT, VN_INERT_60, VN_INERT_RES, VN_INERT_OTHER,   // FG inert (once per kind)
    VN_CACHE,            // vectors seeded from gvcache (their check starts)
    VN_SEARCH,           // the first game-frame scan of a searched title
    VN_WALK_STUCK,       // the scan walker cannot get through the frame: the budget ends before the cursor
    VN_WALK_CHANGED,     // ... the frame structure keeps changing
    VN_CAND,             // a candidate goes to the canvas check (a = width, b = height); at most every VN_CAND_GAP_US
    VN_TRUST,            // vectors trusted: they make the middle frame
    VN_CONF,             // vectors confirmed and stored in gvcache
    VN_LOST,             // trusted vectors failed the check: own flow again
    VN_NONE_TIME,        // gave up: no trusted vectors after a minutes
    VN_NONE_CPU,         // gave up: scan-walk CPU budget used
    VN_NONE_DEC,         // gave up: every decode of every candidate failed
    VN_NONE_OFF,         // gave up: the canvas switched game vectors off
    VN_NONE_CACHE,       // gave up at load: gvcache says vectors failed in earlier sessions
    VN_LADDER_CV_GAME,   // frame-120 ladder step 1: canvas in game memory (a = lite mode, 0 = full)
    VN_LADDER_CV_POOL,   // frame-120 ladder step 2: canvas via external netpool (a = 10 when 10-bit)
    VN_LADDER_CV_10BIT,  // frame-120 ladder step 3: 2_10_10_10 (0x88000000) ~30 fps auto-enabled canvas_10bit
    VN_LADDER_CLASSIC,   // frame-120 ladder step 4: classic 2.36 fallback (a = shortfall*10 MB or w, b = fmt or h, s = reason)
    VN_LADDER_NATIVE_60, // frame-120 ladder step 5: native 60 fps, FG not needed
    VN_LADDER_SCAN_ONLY, // frame-120 ladder step 5: <=30 fps native + PM4/profile scan-only (a = shortfall*10 or w, b = fmt or h, s = reason)
    VN_CAM,              // cam_cb: camera ViewProj confirmed in the shadow (30/30 good checks)
    VN_PRO,              // PROTRY: the PS4 Pro check at frame 120 (a & 0xff = prodiag.h PRO_G_*, a bit 8 = the offer was
                         // said before; b = (w << 16) | h, or the format for PRO_G_FMT). Said by main.c pro_gate_say only.
    VN_LADDER_LATE60,    // late canvas start after native_60fps + >= 8 s at 30 fps (a = step 1/2/3 started, 0 failed: s = reason;
                         // b = lite mode, or 10 for 10-bit in the pool)
    VN_NP_OFF,           // netpool: 127.0.0.1:9090 (GoldHEN BinLoader) refused the connect, no external pool this launch
    VN_UPD,              // updnotice.h: the update server lists a newer build (s = its version; a hint, unsigned here)
    VN_CAM_LOST,         // CAMPUB: the camera path's camera failed the pixel vote for the session (once): the 2.36 tier
    VN_KINDS
};

#define VN_N           8u          // queued messages
#define VN_LEN         160u        // bytes per message incl. NUL (OrbisNotificationRequest.message is 1024)
#define VN_MAX_CHARS   80u         // characters (UTF-8 code points) per message
#define VN_GAP_US      3000000ull  // between two messages on screen
#define VN_CAND_GAP_US 15000000ull // VN_CAND at most this often
#define VN_LOST_GAP_US 15000000ull

typedef struct {
    volatile uint32_t lock;
    uint32_t head, tail, lost, sent;
    uint64_t next_ok;               // consumer: no message before this time
    uint64_t kind_t[VN_KINDS];      // producer: last time this kind was queued (0 = never)
    uint32_t once;                  // producer: kinds that are said once per session (bit = kind)
    char last[VN_LEN];              // consumer: the last message sent (duplicates dropped)
    char msg[VN_N][VN_LEN];
    uint8_t kindq[VN_N];            // the kind of each queued message (vn_q_purge)
} vn_queue_t;

// pure queue logic (host-tested, tools/tests/test_vnotify.py)
// push one formatted message of kind (min_gap_us: per-kind throttle, 0 = none; once: at most once per session).
// Returns 1 queued, 0 dropped (off / contended / full / duplicate / throttled / said already)
int vn_q_push(vn_queue_t *q, uint32_t kind, const char *text, uint64_t now, uint64_t min_gap_us, int once);
// consumer: 1 = *out holds the next message to send now (rate limit VN_GAP_US), 0 = nothing due
int vn_q_pop(vn_queue_t *q, uint64_t now, char *out, size_t cap);
// drop the queued messages whose kind bit is in mask (order kept); returns how many (0 when the lock is contended)
uint32_t vn_q_purge(vn_queue_t *q, uint32_t mask);
// 1 = the kind talks about FG's vector search (held / dropped by the FG gate)
int vn_fg_kind(uint32_t kind);
// copy at most cap - 1 bytes and at most VN_MAX_CHARS code points without cutting a UTF-8 sequence
size_t vn_copy_utf8(char *dst, size_t cap, const char *src);
uint32_t vn_utf8_chars(const char *s);
// the message text of an event (prefix "VCFG: "), a / b / s as the kind wants them; returns the length
size_t vn_format(char *out, size_t cap, uint32_t kind, uint32_t a, uint32_t b, const char *s);

// plugin API
void vn_event(uint32_t kind, uint32_t a, uint32_t b);
void vn_event_s(uint32_t kind, const char *s);
void vn_event_full(uint32_t kind, uint32_t a, uint32_t b, const char *s);
// FG inert reason (main.c g_inert_reason) -> the event kind (VN_INERT_*), -1 = not inert
int vn_inert_kind(const char *reason);
// IO thread: the flag at the first call; sends at most one message. Returns 1 with the text in *sent (for the logs)
int vn_io_tick(uint64_t now, char *sent, size_t cap);
int vn_enabled(void);
// FG gate: hold the FG kinds until vn_fg_decide; decide: live 1 / not live 0 (no-op while undecided = -1)
void vn_fg_hold(void);
void vn_fg_decide(int live);
int vn_fg_state(void);   // 0 open (no gate), 1 holding, 2 FG live, 3 FG not live
uint32_t vn_lost(void);
