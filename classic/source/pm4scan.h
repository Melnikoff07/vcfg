// pm4scan: bounded walker over GNM draw command buffers (PM4, GFX7 / Liverpool) for the velocity-buffer scanner.
// Pure C, no PS4 calls: memory checks and the clock come in as callbacks, so tests/test_pm4scan.c runs it on a PC
// with synthetic command buffers. Two jobs:
//  * FULL (scanner frames, 1 in N): table of every render / depth target the frame writes (address, size, format,
//    tiling, draws, passes, MRT, depth test, clears, aliasing, later sampling through a T# in user data).
//  * TRACK (every frame while a candidate is being captured): where the tracked target was written last and where
//    its memory is overwritten by another target (= the latest point at which a copy is still valid), plus the
//    compute shader registers the game had at that point (our copy dispatch must restore them).
// Register offsets (dword index inside the context / SH register space) and field layouts are GFX7 (CIK) values,
// checked against linux drivers/gpu/drm/amd/include/asic_reg/gca/gfx_7_2_{d,sh_mask,enum}.h; PM4 opcodes against
// Mesa sid.h / shadPS4 pm4_opcodes.h. See docs/VELOCITY_RU.md, section "Registers".
#pragma once
#include <stdint.h>
#include <stddef.h>

#define PM4_MAX_RT     64     // distinct targets per frame (more are counted in `rt_overflow`)
#define PM4_MAX_ENTRY  64     // top-level DCB entries per submit call that we can track
#define PM4_MAX_DEPTH  8      // IB nesting we follow (GNM uses 1..3 levels for nested / chained command buffers)
#define PM4_MAX_PASSNAME 24
#define PM4_MAX_MARK   48     // debug-marker pass names remembered per frame

// ---- context register indices: (byte address - 0x28000) / 4 ----
#define CTX_DB_RENDER_CONTROL   0x000
#define CTX_DB_DEPTH_VIEW       0x002
#define CTX_DB_HTILE_DATA_BASE  0x005
#define CTX_PA_SC_SCREEN_SCISSOR_BR 0x00D
#define CTX_DB_DEPTH_INFO       0x00F
#define CTX_DB_Z_INFO           0x010
#define CTX_DB_STENCIL_INFO     0x011
#define CTX_DB_Z_READ_BASE      0x012
#define CTX_DB_Z_WRITE_BASE     0x014
#define CTX_DB_DEPTH_SIZE       0x016
#define CTX_DB_DEPTH_SLICE      0x017
#define CTX_PA_SC_WINDOW_SCISSOR_BR 0x082
#define CTX_CB_TARGET_MASK      0x08E
#define CTX_CB_SHADER_MASK      0x08F   // which MRT outputs the bound pixel shader exports (set with the PS state)
#define CTX_PA_SC_GENERIC_SCISSOR_BR 0x091
#define CTX_PA_SC_VPORT_SCISSOR_0_BR 0x095
#define CTX_PA_CL_VPORT_XSCALE  0x10F
#define CTX_PA_CL_VPORT_XOFFSET 0x110
#define CTX_PA_CL_VPORT_YSCALE  0x111
#define CTX_PA_CL_VPORT_YOFFSET 0x112
#define CTX_DB_DEPTH_CONTROL    0x200
#define CTX_CB_COLOR_CONTROL    0x202
#define CTX_PA_SC_MODE_CNTL_0   0x292   // bit 1: VPORT_SCISSOR_ENABLE
#define CTX_CB_COLOR0_BASE      0x318   // + 15 * n for target n (0x3C bytes per target)
#define CB_STRIDE 15
#define CB_BASE   0
#define CB_PITCH  1
#define CB_SLICE  2
#define CB_VIEW   3
#define CB_INFO   4
#define CB_ATTRIB 5
#define CB_CMASK  7
#define CB_FMASK  9
#define CB_CLEAR0 11
#define CB_CLEAR1 12
// ---- SH register indices: (byte address - 0xB000) / 4 ----
#define SH_USER_DATA_PS_0       0x00C
#define SH_USER_DATA_VS_0       0x04C
#define SH_COMPUTE_NUM_THREAD_X 0x207
#define SH_COMPUTE_PGM_LO       0x20C
#define SH_COMPUTE_PGM_RSRC1    0x212
#define SH_COMPUTE_USER_DATA_0  0x240

// compute registers our copy dispatch overwrites (restored after it, see pm4_csregs_t)
#define PM4_NCS 9
static const uint16_t pm4_cs_reg_idx[PM4_NCS] = { 0x207, 0x208, 0x209, 0x20C, 0x20D, 0x212, 0x213, 0x240, 0x241 };
typedef struct { uint32_t v[PM4_NCS]; uint32_t known; } pm4_csregs_t;   // known: bit i = value i was seen this frame

// descriptor of a target: what stays the same from frame to frame and run to run (addresses do not)
typedef struct {
    uint32_t depth;     // 0 colour (CB), 1 depth (DB)
    uint32_t fmt;       // CB_COLOR_INFO.FORMAT (= IMG_DATA_FORMAT numbering) or DB_Z_INFO.FORMAT (1 Z16, 2 Z24, 3 Z32F)
    uint32_t num;       // CB_COLOR_INFO.NUMBER_TYPE (0 UNORM 1 SNORM 4 UINT 5 SINT 6 SRGB 7 FLOAT), 7 for Z32F
    uint32_t pitch;     // pixels
    uint32_t alloc_h;   // rows of the allocation (CB_COLOR_SLICE / DB_DEPTH_SIZE)
    uint32_t tile;      // tile mode index (CB_COLOR_ATTRIB / DB_Z_INFO)
} pm4_desc_t;

#define PM4RT_FASTCLEAR   0x0001u  // CB_COLOR_INFO.FAST_CLEAR (CMASK fast clear possible: untouched tiles not in memory)
#define PM4RT_COMPRESSED  0x0002u  // CB_COLOR_INFO.COMPRESSION (FMASK) or DB_Z_INFO.TILE_SURFACE_ENABLE (HTILE)
#define PM4RT_ELIMINATE   0x0004u  // written by a CB_COLOR_CONTROL.MODE != NORMAL pass (eliminate fast clear, resolve)
#define PM4RT_DMACLEAR    0x0008u  // DMA_DATA fill over its range
#define PM4RT_DMAWRITE    0x0010u  // DMA_DATA copy into its range
#define PM4RT_ALIASED     0x0020u  // another target / DMA wrote over its memory after its last write
#define PM4RT_ZCLEAR      0x0040u  // DB_RENDER_CONTROL.DEPTH_CLEAR_ENABLE draw
#define PM4RT_MSAA        0x0080u
#define PM4RT_SAMPLED     0x0100u  // a T# with its base address was bound after its first write
#define PM4RT_DISPLAY     0x0200u  // it is one of the game's display buffers
#define PM4RT_WITHMRT     0x0400u  // written together with other colour targets (MRT)
#define PM4RT_DECOMP      0x0800u  // depth probe: a draw ran with it bound as DB and DB_RENDER_CONTROL DEPTH/STENCIL_COPY or
                                   // DEPTH/STENCIL_COMPRESS_DISABLE set (HTILE decompress / depth copy pass)
#define PM4RT_TSONLY      0x1000u  // entered from a T# only (tsharp_is_surface_candidate: no CB/DB write seen when it was
                                   // added); its draws / zdraws 20 are placeholders for the ranking, wdraws / wzdraws are
                                   // the real CB/DB writes (0 = never a render / depth target in this frame). Read by the
                                   // alias rule (mark_alias_full), pm4_merge and the gv_wide writer-unknown gate
#define PM4RT_HTILE_DIRTY 0x2000u  // compressed HTILE DB writes ran after the last HTILE decompress on this surface
#define PM4RT_ZCOPY       0x4000u  // T#-only depth surface populated by a CS raw V# buffer copy from a DB depth target

typedef struct {
    uint64_t base, size;        // bytes
    pm4_desc_t d;
    uint32_t w, h;              // active area at the last write (scissors / viewport), pixels
    uint32_t bpp, nch;          // bytes per pixel, channels
    uint32_t slot_mask;         // CB slots (bits 0..7) it was bound to; bit 8 = DB
    uint32_t draws, zdraws;     // draws that wrote it, of those with depth test on
    uint32_t first_draw, last_draw, first_pass, last_pass;
    uint32_t flags;
    uint32_t samp_draw;         // first draw / dispatch index that bound it as a texture after its first write (0 none)
    uint32_t samp_ps, samp_cs;  // how many draws / dispatches bound it as a texture (after the first write)
    uint32_t zfunc[8];          // depth: ZFUNC of the draws that wrote it (reversed Z = GREATER / GEQUAL)
    uint32_t ordinal;           // n-th distinct address with this descriptor, in first-write order (0-based)
    uint32_t clear_word[2];     // CB_COLOR_CLEAR_WORD0/1 at the last write (fast clear value)
    uint32_t mark;              // index of the debug-marker pass name active at the first write (+1, 0 = none)
    uint32_t samp_t[8];         // merged build: the first T# the game bound with this base address (valid if samp_draw)
    int32_t score;              // velocity / depth candidate score (pm4_rank)
    uint32_t decomp;            // depth probe: decompress / copy draws over it (see PM4RT_DECOMP)
    uint32_t wdraws, wzdraws;   // real CB/DB draws (without the T#-only placeholders, see PM4RT_TSONLY)
    uint32_t samp_last;         // the last draw / dispatch index (samp_draw numbering) that bound it as a texture (0 none)
} pm4_rt_t;

// what the frame tracker found for the tracked target in one submit call
typedef struct {
    int      written;           // written at least once this frame (so far)
    uint64_t addr, size;        // address of the tracked instance this frame (the `ordinal`-th one)
    uint32_t w, h;
    // last write: entry index in the CURRENT call (-1 = in an earlier call of this frame) and the top-level dword
    // offset just after the top-level packet that contained the write
    int32_t  lw_entry; uint32_t lw_end;
    // first overwrite after the last write (alias): entry + top-level packet offset (cut BEFORE that packet)
    int      aliased;
    int32_t  al_entry; uint32_t al_off;
    int      al_nested;         // the overwrite was inside a nested IB (we can only cut before the whole IB packet)
    pm4_csregs_t al_cs;         // game compute registers at the alias point
    uint32_t rewritten;         // written again after an alias (several epochs per frame: which one is velocity?)
    uint32_t ord_seen;          // distinct addresses with the tracked descriptor this frame
} pm4_track_t;

// ---- camera constant-buffer / SRT discovery & live binding watch (cam_cb) ----
#define PM4_MAX_CAM_CB     64   // internal pool per scan frame; pm4_rank compacts & sorts top <= 16
#define PM4_CAM_OUT_MAX    16   // max ranked camera CB candidates kept after pm4_rank
#define PM4_CAM_ZSLOTS      8   // distinct depth RT bases tracked per frame for main-depth zdraw share
#define PM4_CAM_TBL_CACHE  32   // shared EUD/SRT tables cached so seen_tbl skips still credit zdraws in O(1)
#define PM4_CAM_TBL_EXT   256   // CAMLIVE: overflow table cache matching seen_tbl[256] (CUSA00207 > 32 early shadow tables)
#define PM4_MAX_CAM_WATCH   4   // watched bindings resolved during PM4_TRACK on capture frames

#define PM4_CAMF_VSHARP  0x0001u  // 4-dword V# constant buffer (64..4096 B, bit 29 MTYPE allowed, ADD_TID rejected)
#define PM4_CAMF_SRT     0x0002u  // 2-dword user-SGPR shader resource / constant table pointer (64..2048 B)
#define PM4_CAMF_VS      0x0004u  // bound in VS user data
#define PM4_CAMF_PS      0x0008u  // bound in PS user data
#define PM4_CAMF_CS      0x0010u  // bound in CS user data
#define PM4_CAMF_CSTAA   0x0020u  // bound in a CS dispatch that sampled a scene / depth T#
#define PM4_CAMF_MAINZ   0x0040u  // shared by >= 50% of z-draws of the main depth target
#define PM4_CAMF_RING    0x0080u  // one binding seen at several addresses (ring-allocated / per-draw CB or EUD table)
#define PM4_CAMF_EUDTBL  0x0100u  // CAMLIVE2: SRT block already contains >= 2 V#/T# descriptors (resource table, rank below V# CBs)
#define PM4_CAM_NESTED   0x8000u  // camtrust: tbl_dw flag: the CB is the block a 2-dword pointer at table dword (tbl_dw & 0x7FFF) points to
#define PM4_CAM_ALT_MAX  15u      // CAMLIVE2: extra distinct live VAs kept per watched binding across a multi-shader pass

typedef struct {
    uint64_t base;                    // GPU virtual address (4-byte aligned)
    uint32_t bytes;                   // byte size (64..4096 for V#, 64..2048 for SRT)
    uint32_t flags;                   // PM4_CAMF_*
    uint32_t zdraws;                  // z-draws on the main depth target (finalized in pm4_rank)
    uint32_t zd_total;                // z-draws across any depth target
    uint32_t cs_disps, cs_taa;        // CS dispatches, CS dispatches sampling scene/depth T#
    int32_t  score;                   // camera CB ranking score (finalized in pm4_rank)
    uint8_t  stage;                   // primary binding stage: 0 VS, 1 PS, 2 CS
    uint8_t  ud_slot;                 // user-SGPR index 0..14
    uint16_t tbl_dw;                  // 0xFFFF = inline V# / direct SRT, else dword offset inside EUD table
    uint32_t first_draw, last_ev;
    uint16_t zd_by_z[PM4_CAM_ZSLOTS]; // z-draws per depth target slot (cam_z_base[])
} pm4_cam_cb_t;

typedef struct {
    uint8_t  stage;                   // 0 VS, 1 PS, 2 CS
    uint8_t  ud_slot;                 // 0..14
    uint8_t  kind;                    // 0 V#, 1 SRT
    uint8_t  found;                   // 1 once resolved in this frame
    uint8_t  nalt;                    // CAMLIVE2: distinct later VAs seen on this pass (0..max_alt)
    uint8_t  max_alt;                 // CAMLIVE2: extra distinct VAs to collect before watch_done (0 = stop on first)
    uint16_t tbl_dw;                  // 0xFFFF = inline V# / direct SRT, else EUD dword offset
    uint16_t min_draws;               // minimum f->draws before CS watch matches (avoids early pre-Z compute)
    uint32_t exp_bytes;               // expected CB size (bytes)
    uint64_t resolved_base;           // live GPU VA resolved on this frame
    uint32_t resolved_bytes;          // live CB size resolved on this frame
    uint32_t alt_bytes[PM4_CAM_ALT_MAX];
    uint64_t alt_base[PM4_CAM_ALT_MAX];
} pm4_cam_watch_t;

typedef int      (*pm4_readable_fn)(const void *p, size_t n, void *user);   // 1: [p, p+n) is CPU-readable
typedef uintptr_t (*pm4_region_end_fn)(const void *p, void *user);       // end of the readable VM region holding p, 0: unknown
typedef uint64_t (*pm4_clock_us_fn)(void *user);

enum { PM4_FULL = 1, PM4_TRACK = 2 };
enum { PM4_OK = 0, PM4_ABORT_TIME = 1, PM4_ABORT_SIZE = 2, PM4_ABORT_BADPKT = 3, PM4_ABORT_UNREADABLE = 4,
       PM4_ABORT_RESYNC = 5 };   // RESYNC: resumed walk, the frame no longer has the pass of the cursor (rs_mismatch)

// ---- TAA resolve pass detector (gv_taa; gv.c sets taa_on only during the velocity SEARCH, 0 = no work at all) ----
// A draw / dispatch whose user data and descriptor tables hold, among the screen-size 2D T#s: a 2-channel float
// texture (16_16 / 32_32 FLOAT = the velocity buffer), a depth texture (32 FLOAT), and >= 2 colour textures of which
// one is the history (not written yet this frame and written later in it = copied for the next frame; or the PS writes
// the same format elsewhere = ping-pong; or a CS binds two not-yet-written colour textures of one descriptor = in/out
// pair). A PS must write 1..2 colour targets and no depth (a G-buffer draw reads its material tables, not a history).
// The reads are what the tables hold, not what the shader samples: the confirm-by-content still decides.
#define PM4_MAX_TAA    8u     // signature events kept per scan frame (distinct velocity / history pairs)
#define PM4_TAA_EVT    12u    // screen-size T#s remembered per event
#define PM4_TAA_TBL_MAX 768u   // taa2-b: tables (with nested) the detector reads per walk piece; frames seen: 330..714
typedef struct { uint64_t base; uint16_t dfmt, nfmt, w, h; } pm4_taa_tex_t;
typedef struct {
    uint64_t vel, depth, cur;   // velocity T# (2-channel float), depth T#, a colour read already written this frame
    uint64_t hist[2];           // history candidates (0 none)
    uint8_t  how[2];            // 1 written later this frame (pending until pm4_taa_finalize), 2 PS ping-pong, 3 CS pair
    uint8_t  cs, ok;            // ok: some history confirmed (pm4_taa_finalize); hist[ok - 1] is the one
    uint16_t vel_fmt, vel_num, vel_w, vel_h;
    uint32_t ev, ev_d, hits;    // first event (draws + dispatches), draws before it, events with this velocity / history
} pm4_taa_t;

#define PM4_MAX_ZOP    32u
#define PM4_MAX_CSCOPY 16u
typedef struct { uint64_t base; uint32_t pitch, fmt, ndec; uint8_t has_c, end_c; } pm4_zop_t;
typedef struct { uint64_t a, b, bytes; } pm4_cscopy_t;
typedef struct {
    uint8_t  seen_cb, seen_t;
    uint32_t cb_fmt, cb_num, cb_tile, cb_pitch, cb_alloch, cb_info, cb_attrib;
    uint32_t t_tile, t_dfmt, t_nfmt, t_w, t_h, t_pitch, t6;
} pm4_pro_disp_t;

typedef struct {
    // ---- configuration (set before pm4_frame_begin) ----
    uint32_t mode;              // PM4_FULL | PM4_TRACK
    pm4_readable_fn readable; pm4_clock_us_fn clock; void *user;
    // crash2: optional uncached check of the exact span right before a descriptor-table read (pm4_snap). readable
    // may answer from a per-frame cache; a table pointer is a guess from user data, and the game can protect or unmap
    // that memory later in the frame (CUSA29533 beta14: SIGSEGV in pm4_snap on a prot=0 anon page). NULL = as before.
    pm4_readable_fn readable_fresh;
    // crashfix (CUSA29533): optional end of the VM region a descriptor table starts in. The table read is clamped to it
    // (a table does not span regions; the fixed 128-dword read did, into a region the game released). NULL = no clamp.
    pm4_region_end_fn region_end;
    uint32_t budget_us;         // walk time per frame (all calls), then abort
    uint32_t max_dwords;        // total dwords per frame
    uint64_t display[8]; uint32_t ndisplay;  // display buffer addresses (excluded from candidates)
    pm4_desc_t trk_desc; uint32_t trk_ordinal; int trk_on, cam_on, watch_only, watch_done;   // tracked target + cam_cb gates
    // ---- register shadow (current state while walking). Kept across frames: the hardware keeps register state
    // between submits too, and a game may bind a target once and draw into it in the next frame's first call ----
    uint32_t ctx[0x400], sh[0x400];
    uint32_t cs_seen;           // bit i: pm4_cs_reg_idx[i] was written THIS frame (restore only what the game set)
    int      top_chained; uint32_t top_chain_off, cur_top_end;
    // ---- per frame results ----
    uint32_t dwords, packets, ibs, ib_unreadable, draws, dispatches, passes, dma, loads, clear_state, tsharp_hits;
    // crash2 / crashfix: game memory gone between check and read: a table or camera-watch read refused by
    // readable_fresh (cached yes, gone now), a table copy that faulted (pm4_snap_safe), or a walked entry that
    // faulted in its DCB / IB / LOAD_*_REG / watch reads (pm4_walk_entry guard: entry ends PM4_ABORT_UNREADABLE)
    uint32_t tables_gone;
    uint32_t tables_read, rt_overflow, type0, depth_max, calls, entries, ce_entries;
    uint32_t tables_us;         // CPU time inside descriptor-table reading (scan_user_data with a table pointer)
    uint32_t mem_calls, mem_q, mem_gap, mem_us;   // filled by the caller (gv.c mem_ok): checks, system queries, gaps
                                                  // cached by one query, us inside the queries (this walk / summed)
    uint32_t zdecomp;           // draws with DB_RENDER_CONTROL copy / compress-disable bits and a depth target bound
    uint64_t t_start; uint32_t us; int abort; uint32_t abort_at_dw;   // us = CPU time spent walking this frame
    // discovery walk (trk_on 0): a malformed packet (type 1 / runs past its buffer) ends only its IB level, counted
    // here with the first bad header and the frame dword it was met at; a tracking walk still aborts (BADPKT)
    uint32_t badpkt, bad_hdr, bad_at_dw;
    pm4_rt_t rt[PM4_MAX_RT]; uint32_t nrt;
    char marks[PM4_MAX_MARK][PM4_MAX_PASSNAME]; uint32_t nmark, cur_mark;
    pm4_track_t trk;
    // ---- resumable discovery walk (gvwalk). A scan frame that hits budget_us is continued on later frames: the
    // caller sets rs_on and the cursor (pm4_resume_cursor of the previous piece) before pm4_frame_begin. Up to the
    // cursor the walk is 'writes only' (registers, CB/DB writes, passes, aliases, markers, IBs: no descriptor tables,
    // no T# matching); from the event at the cursor on it is the normal discovery walk. The cursor is a
    // position in the pass structure, not a dword offset: the rs_pass-th pass (target-set changes, as f->passes) with
    // the target-set hash rs_set, rs_off events (draws + dispatches) after the pass's first event. A pass with fewer
    // events this frame resumes at the next pass; another target set at that pass = the frame changed (rs_mismatch,
    // abort PM4_ABORT_RESYNC); a frame that ends before it leaves rs_skip set ----
    uint32_t rs_on, rs_pass, rs_off, rs_ev; uint64_t rs_set;   // configuration (kept by pm4_frame_begin)
    uint32_t rs_skip, rs_mismatch;                      // still before the cursor / the frame changed
    // tolerant resync (gvwalk round 2; NP11: the early passes of CUSA13323 split / merge from frame to frame, 5-7 vs
    // 5-5, so the strict 'same pass number' rule restarted every scan): the cursor's pass is the one with its target
    // set at the same pass number, or at another number within +-PM4_RS_PASS_WIN where the cursor's event index
    // (rs_ev) comes within PM4_RS_SLACK events; RESYNC only past that window (rs_inpass = matched pass + 1)
    uint32_t rs_drift, rs_inpass, rs_drifted;
    uint32_t rs_ev0, rs_d0;                             // first event walked fully, draws before it
    // work-notify (gv_scan titles only, pm4_resume_policy_x; 0 = everything as before):
    // rs_xcall: call-anchored resume. The cursor also keeps the submit call it is in (rs_call) and the counters at that
    //   call's start; a later piece does not read the calls before it at all (pm4_call_begin marks them skipped,
    //   pm4_walk_entry returns at once), starts the cursor's call with those counters and the register shadow kept from
    //   the last piece (the state at the same place of a frame of the same structure), and walks 'writes only' from the
    //   call's start to the cursor. The prefix then keeps no facts (the earlier pieces have them): pm4_merge_add adds
    //   the pieces instead of taking the write facts from the last one. CUSA00411 (~58 submit calls, ~600k dw a frame):
    //   the prefix from the frame start alone took the 10 ms budget at ~1300 events (wave 1), now it is one call long.
    // rs_weak: a pass whose target set differs from the cursor's only in addresses (descriptor hash rs_dset equal, a
    //   ping-pong history / TAA pair) at the EXACT pass number also resumes (CUSA05571 wave 1: 16_16 960x540 pair at
    //   two addresses, pieces 5 frames apart = other parity -> 'frame structure changed' every scan)
    // budget_fine: the clock is read every 64 packets (512 before) and after every event that read descriptor tables
    //   (CUSA05571: ~34 us per table, 12.9 ms pieces on a 10 ms budget)
    uint32_t rs_xcall, rs_weak, budget_fine;            // configuration (pm4_resume_arm)
    uint32_t rs_call, rs_cd, rs_cdisp, rs_cpass, rs_cpev0; uint64_t rs_cset, rs_cdset, rs_dset;   // cursor's call start
    uint32_t cs_call, cs_d, cs_disp, cs_pass, cs_pev0; uint64_t cs_set, cs_dset;   // start of the call being walked
    uint32_t xskip_now, xskipped, tbl_dirty;            // this call is skipped / calls skipped this frame / tables read
    // the call's identity check: the target set of the first draw of the call being walked (cs_fset, cs_fdset) and of
    // the cursor's call (rs_cfset / rs_cfdset, 0 = unknown). A call-anchored piece whose call starts with another set
    // = another call at that index (a call inserted / dropped before it): rs_mismatch, the scan restarts as before
    uint64_t cs_fset, cs_fdset, rs_cfset, rs_cfdset; uint32_t cs_fset_ok, xinj;
    // round 2 (wave 2: per-call draw counts drift by ~10 on CUSA00411, CUSA05571 is ONE 100-145k dw entry walked at
    // 1-10 dw/us): rs_jump = jump resume. The cursor is the place the last piece stopped: (submit call, entry, dword
    // offset, entry size) plus the counters there. A later piece does not read the calls / entries before it, and in
    // that entry jumps to the same relative offset (scaled by the entry's new size), resynchronised to a packet start
    // by a chain of valid PM4 headers (pm4_sync), then walks fully with the counters and the register shadow of the
    // stop point. No event matching (drift-proof); the pieces are added (pm4_merge_add). A frame that ends before the
    // cursor's call / entry = the frame is done (its tail is the part already walked)
    uint32_t rs_jump, rs_jcall, rs_jentry, rs_jdoff, rs_jesz, rs_jd, rs_jdisp, rs_jpass, rs_jpev0;
    uint64_t rs_jset, rs_jdset;
    uint32_t jumped, jump_dw, jump_try;                 // this piece jumped (at dword jump_dw, after jump_try probes)
    uint32_t stop_entry, stop_off, stop_esz, stop_call; // where this walk stopped (top-level entry, dword offset, size)
    uint32_t stop_iboff, stop_ibsz;                     // ... and inside the first-level IB it was in (0 = top level)
    uint32_t rs_jiboff, rs_jibsz, jump_ib;              // jump into that IB too (pending until the IB is entered)
    uint32_t stop_d, stop_ch[PM4_MAX_DEPTH + 1], stop_doff[PM4_MAX_DEPTH + 1], stop_dsz[PM4_MAX_DEPTH + 1];
    uint32_t stop_dhdr[PM4_MAX_DEPTH + 1]; uint64_t stop_dbase[PM4_MAX_DEPTH + 1];
    uint32_t rs_jd_stk, rs_jch[PM4_MAX_DEPTH + 1], rs_jdoff_s[PM4_MAX_DEPTH + 1], rs_jdsz_s[PM4_MAX_DEPTH + 1];
    uint32_t rs_jdhdr[PM4_MAX_DEPTH + 1]; uint64_t rs_jdbase[PM4_MAX_DEPTH + 1];
    // the call before (a piece that stops before the first draw of its call anchors there: its identity is known)
    uint32_t pcs_ok, pcs_call, pcs_d, pcs_disp, pcs_pass, pcs_pev0; uint64_t pcs_set, pcs_dset, pcs_fset;
    uint64_t last_dset;                                 // descriptor-only hash of the bound target set (no addresses)
#define PM4_CALL_LOG 64u
    uint32_t call_ev[PM4_CALL_LOG];                     // events before each submit call (~0u = skipped), diagnostics
    uint32_t pass_ev0;                                  // event index of the current pass's first event
    pm4_csregs_t entry_cs[PM4_MAX_ENTRY];   // game compute registers at the START of each entry of the current call
    // ---- internal ----
    uint64_t last_set;          // hash of the bound target set (pass counter)
    uint32_t pending_tsharp;    // a NOP "T# in the next SET_SH_REG" marker was seen
    uint64_t seen_tbl[256];     // descriptor tables already scanned this frame (open addressing, 0 = empty)
    uint32_t ord_n; uint64_t ord_addr[8];   // distinct addresses seen with the tracked descriptor
    int32_t  cur_entry; uint32_t cur_top_off; uint32_t cur_depth;
    pm4_zop_t zop[PM4_MAX_ZOP]; uint32_t nzop;
    pm4_cscopy_t cscopy[PM4_MAX_CSCOPY]; uint32_t ncscopy;
    // ---- camera CB discovery (PM4_FULL) & live binding resolution (PM4_TRACK) ----
    pm4_cam_cb_t cam_cb[PM4_MAX_CAM_CB]; uint32_t ncam_cb;
    uint32_t ncam_watch; pm4_cam_watch_t cam_watch[PM4_MAX_CAM_WATCH];
    uint64_t cam_z_base[PM4_CAM_ZSLOTS]; uint32_t ncam_z;
    uint64_t cam_tbl_ptr[PM4_CAM_TBL_CACHE]; uint64_t cam_tbl_mask[PM4_CAM_TBL_CACHE]; uint32_t ncam_tbl;
    uint64_t cam_tbl_ext_ptr[PM4_CAM_TBL_EXT]; uint64_t cam_tbl_ext_mask[PM4_CAM_TBL_EXT]; uint32_t ncam_tbl_ext;
    // CAMFIX (pm4_rank): the depth target the camera bindings are ranked against (the display-shaped depth with the most
    // z-draws: the geometry pass), and the descriptor + ordinal gvcam anchors its watch to. cam_main_ok 0 = none.
    int cam_main_ok; uint64_t cam_main_base; pm4_desc_t cam_main_desc; uint32_t cam_main_ord, cam_main_zdraws;
    // ---- TAA resolve pass detector (see pm4_taa_t). Configuration: taa_on, taa_sw / taa_sh (display size, 0 = 1920 x
    // 1080), kept by pm4_frame_begin. taa_in / taa_ev: the T#s of the event being scanned; taa: this frame's records ----
    uint32_t taa_on, taa_sw, taa_sh, taa_in, taa_nev, ntaa, taa_drop;
    // mv32: 32_32 FLOAT T#s of the event being scanned (any size) and the 32_32 surfaces of this frame a depth pyramid
    // builds (an event binding a depth texture and >= 2 32_32 FLOAT levels: (min, max) depth, not velocity)
    uint32_t taa_n3232, ntaa_pyr; uint64_t taa_pyr[4], taa_b32[4];
    // taa2: velocity producers: a post-process draw writing one 2-channel FLOAT target (taa_src[i][0]) from another
    // one written earlier this frame (taa_src[i][1]): CUSA13801 composes 094c688000 (the TAA reads it) from the
    // geometry velocity 0932328000 + depth + the previous frame's composed one. taa_tbl_miss: tables the detector
    // read this walk (bounded by PM4_TAA_TBL_MAX)
    uint32_t ntaa_src, taa_tbl_miss; uint64_t taa_src[4][2];
    pm4_taa_tex_t taa_ev[PM4_TAA_EVT];
    pm4_taa_t taa[PM4_MAX_TAA];
    pm4_pro_disp_t pro_disp;    // read-only snapshot of game CB/T# targeting PM4RT_DISPLAY (logged on Pro only)
} pm4_frame_t;

void pm4_frame_begin(pm4_frame_t *f);
// start of one sceGnmSubmit* call (the tracker's entry indices are per call)
void pm4_call_begin(pm4_frame_t *f);
// walk one top-level entry (entry = its index in the current call). Returns PM4_OK or an abort code; after an
// abort the rest of the frame is not walked (results are marked incomplete).
int pm4_walk_entry(pm4_frame_t *f, const uint32_t *dcb, uint32_t ndw, int32_t entry);
// deferred discovery walk (gvp_blind fix A): the top-level entries of a frame's submit calls, kept (pointers and sizes
// only) and walked later, at the flip, when the game has finished writing them (IB calls written after the submit)
#define PM4_DEFER_MAX 96   // round 2: CUSA00411 ~60 submit calls a frame (32 kept, the rest walked at submit)
typedef struct {
    const void *p[PM4_DEFER_MAX]; uint32_t bytes[PM4_DEFER_MAX]; uint16_t call[PM4_DEFER_MAX], entry[PM4_DEFER_MAX];
    uint32_t n, calls;
} pm4_defer_t;
void pm4_defer_reset(pm4_defer_t *q);
// keep the entries of one submit call: 1 = kept, 0 = no room (nothing kept)
int pm4_defer_call(pm4_defer_t *q, uint32_t count, void *const dcb[], const uint32_t *dcbSz);
// walk the kept calls in order (pm4_call_begin per call, the same checks as a direct walk: NULL / unaligned / > 16 MB
// entry = BADPKT), empty the list; returns f->abort
int pm4_defer_walk(pm4_frame_t *f, pm4_defer_t *q);
// top level only, no IB followed, no state: INDIRECT_BUFFER packets and draws (diagnostics); returns packets
uint32_t pm4_top_count(const uint32_t *p, uint32_t ndw, uint32_t *ibs, uint32_t *draws);
// resumable walk: the cursor just after the last event this frame walked (for the next piece's rs_*)
void pm4_resume_cursor(const pm4_frame_t *f, uint32_t *pass, uint64_t *set, uint32_t *off);
// merge the facts an earlier piece of the same frame collected (acc) into this piece (cur): rows matched by base +
// descriptor; T# facts (samp_*, SAMPLED, T#-only rows, w / h refined from a T#) are added (pieces walk disjoint parts
// fully), write facts are this piece's (it saw every CB / DB write from the frame start); rows only acc has are
// appended; tables_read / us / badpkt summed. Frame-level counters stay cur's.
void pm4_merge(pm4_frame_t *cur, const pm4_frame_t *acc);
// the policy of a resumable scan (the caller: gv.c frame_begin / gv_frame_end, submit thread). Per-frame cost stays the
// scan budget (budget_us); between two pieces PM4_RS_GAP frames are not walked. Coverage is in draws walked fully.
#define PM4_RS_PIECES   24u   // frames one scan may take (then the merged partial result is published)
#define PM4_RS_RESTARTS 2u    // frame-structure changes that start the scan over before the partial result is published
#define PM4_RS_GAP      1u    // frames skipped between two pieces
#define PM4_RS_PIECES_MAX 64u // room in pm4_resume_t.piece: a caller may raise the limit (gv_scan titles: max_pieces)
#define PM4_RS_PASS_WIN 16u   // tolerant resync: passes around the cursor's pass number searched for its target set
#define PM4_RS_SLACK    64u   // events past the cursor's event index before a lagging pass count starts the search
enum { PM4_RS_ONE = 0,        // one frame (no budget hit, or not resumable): as before
       PM4_RS_DONE,           // the pieces reached the end of the frame
       PM4_RS_LIMIT,          // PM4_RS_PIECES frames, the end not reached
       PM4_RS_STUCK,          // a piece spent its budget before the cursor (no progress)
       PM4_RS_CHANGED,        // the frame structure changed PM4_RS_RESTARTS + 1 times
       PM4_RS_OTHER };        // a piece ended with another abort (size, contended)
typedef struct { uint32_t ev0, ev1, d0, d1, pass, us;   // events / draws walked fully, its own CPU time
                 uint32_t call, skipped, dw, calls; int abort; } pm4_piece_t;   // scan log: anchor call, calls not read, dwords
typedef struct {
    int active;                       // the scan continues on a later frame (cursor below)
    int again;                        // the next first piece is a restart of this scan (restarts kept)
    uint32_t pieces, restarts, wait;  // pieces of this scan, restarts so far, frames to skip before the next piece
    uint32_t pass, off, ev; uint64_t set; // the cursor (pm4_resume_cursor of the last piece; ev = next event index)
    uint32_t drifts;                  // pieces that resumed through the tolerant resync
    uint32_t covered, total;          // draws walked fully over all pieces / draws of the frame (the last piece)
    int result;                       // PM4_RS_* of the published result
    uint32_t npiece; pm4_piece_t piece[PM4_RS_PIECES_MAX];
    uint32_t xcall, weak, fine;       // caller's policy (pm4_resume_policy_x, kept like max_pieces / gap): see rs_xcall
    uint32_t jump;                    // round 2: jump resume (pm4_resume_policy_j), see rs_jump
    uint32_t jcall, jentry, jdoff, jesz, jd, jdisp, jpass, jpev0; uint64_t jset, jdset;   // the stop point
    uint32_t jiboff, jibsz;           // ... inside its first-level IB (0 = top level)
    uint32_t jd_stk, jch[PM4_MAX_DEPTH + 1], jdoff_s[PM4_MAX_DEPTH + 1], jdsz_s[PM4_MAX_DEPTH + 1];
    uint32_t jdhdr[PM4_MAX_DEPTH + 1]; uint64_t jdbase[PM4_MAX_DEPTH + 1];
    uint32_t stuck_same;              // jump pieces that ended at the same stop point (no progress)
    uint32_t jumps, nojump;           // pieces that jumped / could not find a packet start (ended OTHER)
    uint32_t call, cd, cdisp, cpass, cpev0; uint64_t cset, cdset, dset;   // the cursor's call start (xcall) / dset (weak)
    uint64_t cfset, cfdset;           // the target set of the first draw of the cursor's call (identity check)
    uint32_t call_ev0[PM4_CALL_LOG], ncall0;   // events before each submit call in the scan's first piece (diagnostics)
    uint32_t xskipped;                // calls the last piece skipped
    // the last structure change (diagnostics, scan log): events of the published frame and of the changed one at the
    // first submit call whose start differs, that call (~0u = none known), the events at the cursor
    uint32_t chg_call, chg_old, chg_new, chg_ev, chg_n;
    uint32_t max_pieces, gap;         // caller's policy (kept by pm4_resume_step / pm4_resume_abort): 0 = PM4_RS_PIECES /
                                      // PM4_RS_GAP; work-scan sets 48 / 4 for gv_scan titles only
} pm4_resume_t;
// drop a scan in progress (nothing published; the policy fields are kept)
void pm4_resume_abort(pm4_resume_t *rs);
// the caller's policy: pieces per scan (capped at PM4_RS_PIECES_MAX) and frames between two pieces; 0 = the defaults
void pm4_resume_policy(pm4_resume_t *rs, uint32_t max_pieces, uint32_t gap);
// work-notify: call-anchored resume (xcall), weak descriptor match (weak), fine budget clock (fine); 0 = as before
void pm4_resume_policy_x(pm4_resume_t *rs, uint32_t xcall, uint32_t weak, uint32_t fine);
// round 2: jump resume on / off (gv_scan titles), see rs_jump
void pm4_resume_policy_j(pm4_resume_t *rs, uint32_t jump);
// first packet start at or after dword `from` of a buffer of ndw dwords: a chain of `chain` valid type-3 headers
// (reserved bits 0, a known opcode, the size inside the buffer); scans at most `window` dwords. ~0u = none
uint32_t pm4_sync(const uint32_t *p, uint32_t ndw, uint32_t from, uint32_t window, uint32_t chain);
// additive merge of a call-anchored piece (cur: facts from the cursor on; acc: facts before it): counts added, first /
// last ordered, alias of an earlier row by a later write of another surface, ordinals recomputed in first-write order
void pm4_merge_add(pm4_frame_t *cur, const pm4_frame_t *acc);
// before pm4_frame_begin of a scan frame: the cursor into cur (rs_on = 1 while a scan is in progress, else 0)
void pm4_resume_arm(const pm4_resume_t *rs, pm4_frame_t *cur);
// after the walk of a scan frame (cur): 1 = *acc holds the scan result (publish it; rs->result says why), 0 = the scan
// continues on a later frame (*acc holds the merged result so far). acc must not be read by anyone else meanwhile.
int pm4_resume_step(pm4_resume_t *rs, pm4_frame_t *cur, pm4_frame_t *acc);
// rank the table: sets rt[i].score for velocity (colour) and depth candidates, screen = display size
void pm4_rank(pm4_frame_t *f, uint32_t screen_w, uint32_t screen_h);
// TAA detector: confirm the 'written later' histories against the frame's targets (after the walk / the merge of the
// pieces); returns the index of the best confirmed record (the velocity with the most confirmed events, then the largest) or -1
int pm4_taa_finalize(pm4_frame_t *f);
const char *pm4_fmt_name(uint32_t depth, uint32_t fmt);
const char *pm4_num_name(uint32_t num);
int pm4_desc_eq(const pm4_desc_t *a, const pm4_desc_t *b);
// bytes per pixel / channel count of a CB format (0 if unknown)
uint32_t pm4_cb_bpp(uint32_t fmt);
uint32_t pm4_cb_nch(uint32_t fmt);
// merged build (idea of the mode85_mv_scanner variant): tiling index and pitch of the T# the game itself samples this
// target with, if one was seen and its data format fits the target. Returns 1 and fills *tile / *pitch, else 0.
// The capture then uses these instead of the CB / DB derived ones when they differ ([HYP 6]: CB tile index == texture
// tile index; the game's own T# is by construction what reads the surface correctly).
int pm4_rt_game_tsharp(const pm4_rt_t *r, uint32_t *tile, uint32_t *pitch);
