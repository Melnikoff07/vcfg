// evpack_rounds.c - the evidence pack's writer (evpack.h): a second instance of the profile v2 writer (profile.c) with
// its own public names, its own file (opened by the pack, not by title / version), runtime cap and rounds, the large
// tables in a block the pack maps only while part A runs, and a cross-round dedupe of unchanged chunks (SAME records).
// The profile itself (profile.c built alone) is unchanged. Everything here runs on the IO thread except evr_submit /
// evr_flip (the game's submit / flip thread, called by gv.c only while the pack wants entry lists).
#include "evpack.h"

static uint32_t g_evr_rounds = EVP_ROUNDS_DEF, g_evr_cap = EVP_CAP_A, g_evr_reserve = EVP_RESERVE;
#define PROF_I_EVR      1
#define PROF_I_CAP      g_evr_cap
#define PROF_I_ROUNDS   g_evr_rounds
#define PROF_I_RESERVE  g_evr_reserve
#define PROF_I_MAGIC    EVP_MAGIC
#define PROF_I_PON0     0               // quiet until the pack opens a file
// public names of this instance (the profile keeps prof_*)
#define prof_submit       evr_submit
#define prof_flip         evr_flip
#define prof_text         evr_text
#define prof_flush_now    evr_flush_now
#define prof_game_frame   evr_game_frame
#define prof_target       evr_target
#define prof_io_tick      evr_io_tick
#define prof_enabled      evr_enabled
#define prof_set_readable evr_set_readable
#define prof_stats        evr_stats
#define prof_rec_open     evr_rec_open
#define prof_rec_put      evr_rec_put
#define prof_rec_close    evr_rec_close
#define prof_vsharp_cb    evr_vsharp_cb
#define prof_now          evr_now
#define prof_flag_read    evr_flag_read
#define prof_open_file    evr_open_file
#define prof_write        evr_write
#define prof_close        evr_close
#define prof_pstate_t     evr_pstate_t
#define prof_i_mem_need   evr_i_mem_need
#define prof_i_attach     evr_i_attach
#define prof_i_quiesce    evr_i_quiesce
#define prof_i_open       evr_i_open
#define prof_i_close      evr_i_close
#define prof_i_is_open    evr_i_is_open
#define prof_i_rounds_done evr_i_rounds_done
#define prof_i_round      evr_i_round
#define prof_i_bytes      evr_i_bytes
#include "profile.c"

static void evr_set_rounds(uint32_t n, uint32_t cap, uint32_t reserve)
{
    g_evr_rounds = n < 1u ? 1u : n > EVP_ROUNDS_MAX ? EVP_ROUNDS_MAX : n;
    g_evr_cap = cap;
    g_evr_reserve = reserve;
}
static void evr_flush(void) { evr_flush_now(); }
static void evr_tick(uint64_t now) { evr_io_tick("evpack", "evpack", now); }

static const evp_ops_t g_evr_ops = {
    evr_i_mem_need, evr_i_attach, evr_i_open, evr_i_close, evr_i_quiesce, evr_i_is_open, evr_tick, evr_game_frame,
    evr_set_rounds, evr_i_rounds_done, evr_i_round, evr_i_bytes, evr_text, evr_flush, evr_rec_open, evr_rec_put,
    evr_rec_close, evr_set_readable, evr_submit, evr_flip,
};
const evp_ops_t *evr_ops(void) { return &g_evr_ops; }
