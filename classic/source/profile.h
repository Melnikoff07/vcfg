// profile.h - one-run game profile for the open beta: /data/bb_probe/profile-<CUSA>-<ver>.bin (previous run kept as
// .old.bin). A user plays ~5 min once and sends this one file; offline (tools/profile_read.py) it gives the title's
// state (header), its frame structure (submit calls / dw / draws and their drift), the scan / candidate / notify log,
// and RAW command buffers of the game (all submit entries, the IBs and descriptor tables they reference) plus raw
// blocks of the 16_16 / depth candidate targets, for a replay of the walker on the PC. Format: REPORT_NOTIFY.txt
// "profile format v1". Flag /data/bb_probe/profile containing "off" disables (default on in the diagnostic build).
//
// Threads: the game's submit / flip thread only appends (pointer, size) of its submit entries to a list and publishes
// it at the flip (a few stores per entry, while a capture is armed) and counts per-frame statistics. Every read of
// game memory for the capture, every parse (from g_stage only) and every file write is on the IO thread (prof_io_tick)
// within PROF_BUDGET_US per tick, buffered in 16 KB blocks before sceKernelWrite. No dynamic allocation: 16 KB staging
// + 16 KB write buffer. Total cap PROF_CAP.
#pragma once
#include <stdint.h>
#include <stddef.h>

#define PROF_MAGIC   "VCFGPRF2"   // v2 = v1 + PAIR records (gvpairs.h); readers accept both
#define PROF_CAP     (32u << 20)   // bytes per file (v2: +8 MB for <= 6 PAIR records of <= 1.3 MB, REPORT_PAIRS.txt)
#define PROF_ROUNDS  3u            // capture rounds (each: every submit entry of a frame + what it references)
#define PROF_MAXE    192u          // submit entries per frame recorded
#define PROF_MAXP    4096u         // IBs / descriptor tables / constant buffers queued per round (deduplicated;
                                   // v2 camera: 768 ran out in mid-frame on CUSA00207 / 00411 / 05571)
#define PROF_CB_DW   512u          // dwords copied per constant buffer (V#, 64 .. 4096 B; 2 KB covers 784 .. 2048 B CBs)
#define PROF_SEEN    8192u         // dedupe hash slots (13 bits)
#define PROF_TBL_DW  128u          // dwords copied per descriptor table (as pm4scan reads)
#define PROF_IB_MAX  (1u << 20)    // dwords: larger IBs are cut (flag 2)
#define PROF_TGT_N      16u        // candidate targets sampled
#define PROF_TGT_BLK    32u        // raw blocks per target
#define PROF_TGT_BB     2048u      // bytes per block
#define PROF_WBUF_SZ    16384u     // write buffer before sceKernelWrite
#define PROF_BUDGET_US  5000u      // total IO-thread budget per tick (<= 5 ms, incl. targets)

enum { PROF_R_TEXT = 1, PROF_R_SUBMITS = 2, PROF_R_CHUNK = 3, PROF_R_END = 4, PROF_R_PAIR = 5,
       PROF_R_SAME = 7 };   // SAME (evpack only): CHUNK header (28 B) + u32 FNV-1a hash + u32 flags, data = an earlier CHUNK
enum { PROF_K_DCB = 0, PROF_K_IB = 1, PROF_K_TABLE = 2, PROF_K_TARGET = 3 };   // a constant buffer is a TABLE chunk
// constant buffer V# (SQ_BUF_RSRC) -> base and dwords to copy; 0 = not a 64 .. 4096-byte buffer (pure, host-tested)
int prof_vsharp_cb(const uint32_t w[4], uint64_t *base, uint32_t *ndw);
enum { PROF_F_CHANGED = 1, PROF_F_CUT = 2 };

typedef struct { uint64_t a; uint32_t bytes; uint16_t call, entry; } prof_ent_t;

// game thread (gv_rewrite / gv_frame_end): cheap
void prof_submit(uint32_t count, void *const dcb[], const uint32_t *dcbSz);
void prof_flip(void);
// IO thread
void prof_text(const char *line);                       // a log / header line (TEXT record), when the file is open
void prof_flush_now(void);                              // immediate checkpoint flush of buffered records (IO thread)
void prof_game_frame(uint32_t draws);                   // gv: a scan saw a game frame of this many draws
void prof_target(uint64_t addr, uint64_t bytes, const char *desc);   // gv: a candidate target to sample
void prof_io_tick(const char *title, const char *ver, uint64_t now);
int prof_enabled(void);
void prof_stop(const char *why);                        // crashfix: FG inert this boot -> no more copies (IO thread)
// readable check for the IO thread's copies (set by gv.c: its own VirtualQuery based check); NULL = nothing copied
void prof_set_readable(int (*fn)(const void *p, size_t n));
// the statistics line (calls / dw per frame: min, max, histogram), for the header / STATS records
size_t prof_stats(char *out, size_t cap);
// v2: a record of another module (gvpairs.h PAIR), IO thread only, synchronous: prof_rec_open (1 = the file is open and
// len + header fit under the cap; len a multiple of 4), prof_rec_put .. (exactly len bytes; more is dropped), close
// (pads a short record with zeros so the file stays parseable)
int prof_rec_open(uint32_t type, uint32_t len);
void prof_rec_put(const void *p, uint32_t n);
void prof_rec_close(void);
