// VCFG beta self-update client: Ed25519-verified manifest, SHA-256 blob verification,
// simple .new/.old switch with interrupted-switch recovery, and manual rollback.
// Runs ONLY inside the launcher app, never inside a game plugin process.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "update_crypto.h"

#define VCFG_UPD_NFILES            3
#define VCFG_UPD_MAX_MANIFEST      16384u
#define VCFG_UPD_SIG_LEN           64u
#define VCFG_UPD_MIN_BLOB          64u
#define VCFG_UPD_MAX_BLOB          (32u << 20)
#define VCFG_UPD_CHECK_TIMEOUT_MS  5000u

// Expected live plugin filenames (strict allowlist; order matches launcher/src/main.c k_files).
extern const char *const k_vcfg_upd_files[VCFG_UPD_NFILES];

typedef struct {
    char     name[32];
    uint64_t size;
    uint8_t  sha256[32];
    char     sha256_hex[65];
} VcfgUpdFileSpec;

typedef struct {
    char            channel[16];
    char            version[32];
    uint64_t        seq;                 // publish sequence (unix time of the publish, strictly growing); required
    uint64_t        min_launcher_build;
    char            changelog_en[160];
    char            changelog_ru[160];
    VcfgUpdFileSpec files[VCFG_UPD_NFILES];
} VcfgUpdManifest;

typedef struct {
    char installed_ver[32]; // active plugin version (self-updated set or pkg_version)
    char prev_ver[32];      // previous plugin version (non-empty when a complete .old set exists)
    int  can_rollback;      // 1 if all 3 .old files match the hashes in vcfg_plugins.ver.old (same launcher build)
    int  is_updated;        // 1 if live plugins are a self-updated set for env->launcher_build
    uint64_t installed_seq; // seq of the live set: from vcfg_plugins.ver, or the PKG's VCFG_BUILD_EPOCH for a PKG set
    uint64_t prev_seq;      // seq of the .old set (0 = unknown)
    uint64_t skip_seq;      // manual rollback away from this seq: a manifest with seq <= skip_seq is not pushed at startup
} VcfgUpdInfo;

typedef enum {
    VCFG_UPD_OK = 0,
    VCFG_UPD_NO_UPDATE = 1,
    VCFG_UPD_AVAILABLE = 2,
    VCFG_UPD_NEEDS_NEW_PKG = 3,
    VCFG_UPD_DEV_ACTIVE = 4,
    VCFG_UPD_AVAILABLE_ROLLED_BACK = 5,  // newer than installed, but the user rolled back from it: offer on 06 BETA only
    VCFG_UPD_ERR_NET = -1,
    VCFG_UPD_ERR_HTTP = -2,
    VCFG_UPD_ERR_TRUNCATED = -3,
    VCFG_UPD_ERR_TOO_LARGE = -4,
    VCFG_UPD_ERR_BAD_SIG = -5,
    VCFG_UPD_ERR_NO_CRYPTO = -6,
    VCFG_UPD_ERR_UNCONFIGURED_KEY = -7,
    VCFG_UPD_ERR_BAD_MANIFEST = -8,
    VCFG_UPD_ERR_HASH_MISMATCH = -9,
    VCFG_UPD_ERR_BAD_FSELF = -10,
    VCFG_UPD_ERR_DISK_FULL = -11,
    VCFG_UPD_ERR_FS = -12,
    VCFG_UPD_ERR_NO_PREVIOUS = -13,
    VCFG_UPD_ERR_FAULT_ABORT = -14,
    VCFG_UPD_ERR_BACKUP_BAD = -15        // .old does not match its recorded hashes: rollback refused, nothing changed
} VcfgUpdStatus;

typedef enum {
    VCFG_UPD_REC_NONE = 0,
    VCFG_UPD_REC_COMPLETED_NEW = 1,
    VCFG_UPD_REC_RESTORED_OLD = 2,
    VCFG_UPD_REC_NEED_PKG = 3
} VcfgUpdRecoveryResult;

// Return values for VcfgUpdateOps.on_fs_op (host fault-injection only; NULL in production):
//   0 = proceed
//   1 = simulate instant power loss (VCFG_UPD_ERR_FAULT_ABORT; skips in-place undo)
//   2 = simulate OS filesystem/rename error (VCFG_UPD_ERR_FS; triggers error path + undo)
//   3 = simulate ENOSPC disk full (VCFG_UPD_ERR_DISK_FULL; triggers error path + undo)
typedef int (*VcfgUpdHttpWriteCb)(void *ud, const uint8_t *data, size_t len);
typedef void (*VcfgUpdProgressCb)(void *ud, int stage, size_t done, size_t total);

typedef struct VcfgUpdateOps {
    void *ctx;
    // Privacy-strict HTTP GET: returns 0 on HTTP 200 with complete body, negative VCFG_UPD_ERR_* otherwise.
    // If NULL, uses the built-in non-blocking POSIX TCP HTTP/1.1 GET client.
    int (*http_get)(void *ctx, const char *host, int port, const char *path,
                    size_t max_bytes, int timeout_ms,
                    VcfgUpdHttpWriteCb write_cb, void *write_ud,
                    size_t *out_bytes);
    // Signature verifier callback. If NULL, uses vcfg_ed25519_verify_any_slot() (fail-closed without Monocypher).
    int (*verify_sig)(void *ctx, const uint8_t sig[64],
                      const uint8_t pk_primary[32], const uint8_t pk_next[32],
                      const uint8_t *msg, size_t msg_len, int *out_slot);
    // Optional fault-injection hooks for host tests (NULL in production).
    int (*on_fs_op)(void *ctx, const char *op, const char *a, const char *b);
    int (*on_write_limit)(void *ctx, const char *path, size_t nbytes);
    // Optional UI progress callback (stage: 0=manifest, 1=download, 2=verify, 3=switch).
    VcfgUpdProgressCb on_progress;
    void *progress_ud;
    // Optional total HTTP timeout override in ms for host tests (0 = 5000 ms check / 120000 ms blob).
    int http_timeout_override_ms;
} VcfgUpdateOps;

typedef struct {
    const char    *plug_dir;       // e.g. "/data/GoldHEN/plugins" (no trailing slash)
    const char    *host;           // e.g. "62.60.230.108"
    int            port;           // e.g. 80
    const char    *base_path;      // e.g. "/vcfg/beta" (no trailing slash)
    uint64_t       launcher_build; // VCFG_BUILD_EPOCH
    const char    *pkg_version;    // VCFG_VERSION bundled inside this launcher PKG
    const uint8_t *pk_primary;     // 32-byte primary Ed25519 pubkey
    const uint8_t *pk_next;        // 32-byte standby Ed25519 pubkey
} VcfgUpdateEnv;

// Parse and strictly validate manifest.json bytes (returns VCFG_UPD_OK or VCFG_UPD_ERR_BAD_MANIFEST).
int vcfg_update_parse_manifest(const uint8_t *json, size_t len, VcfgUpdManifest *out);

// Compute total download bytes (accounting for identical SHA-256 blobs downloaded once).
uint64_t vcfg_update_download_bytes(const VcfgUpdManifest *m);

// Inspect installed plugin version, previous (.old) version, and rollback availability.
int vcfg_update_get_info(const VcfgUpdateEnv *env, VcfgUpdInfo *out);

// vcfg_update_active_set_ok's answer (0 when check_live is 0: nothing is hashed then) and, when out is given, a
// "plugin_state: OTA ..." diagnostics line from the same scan (no second hashing): the verdict and the presence of
// vcfg_plugins.ver / .ver.old / .ver.new. Changes nothing.
int vcfg_update_active_set_diag(const VcfgUpdateEnv *env, int check_live, char *out, size_t cap);

// Returns 1 if live plugins are a valid self-updated set for env->launcher_build.
int vcfg_update_active_set_ok(const VcfgUpdateEnv *env);

// Startup recovery for an interrupted switch or rollback. The three plugins switch as a SET: every
// candidate set is one hash record (vcfg_plugins.ver.new = target, .ver = current, .ver.old = backup);
// a set is used only when all 3 files matching ITS hashes are found (live / .new / .old), so the
// result is always one version (target first, then current, then backup), never a mix.
// A .old set is kept only while it matches .ver.old; otherwise it is dropped.
int vcfg_update_recover(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops,
                        char *msg_out, size_t msg_cap);

// Fetch manifest.json + manifest.sig over plain HTTP (5 s total time budget), verify Ed25519
// signature before parsing, validate schema/channel/min_launcher_build. An update only moves FORWARD:
// NO_UPDATE when the manifest version equals the installed one or manifest.seq <= installed_seq
// (stale file on the server, older build, replay); AVAILABLE_ROLLED_BACK when seq <= skip_seq.
// Does NOT modify plugins on disk.
int vcfg_update_check_remote(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops,
                             int dev_active, VcfgUpdManifest *out_manifest,
                             int *out_key_slot);

// Apply a verified manifest: download 3 files to <name>.new, verify size + FSELF + SHA-256,
// then rename live -> <name>.old (replacing any older .old) and <name>.new -> live.
// Checks every write and rename; restores complete old set and returns error on any failure.
// Never called without explicit user consent.
int vcfg_update_apply(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops,
                      const VcfgUpdManifest *m);

// Manual rollback: restore the complete .old set back to live using the same interrupted-switch
// discipline. Every .old file is checked against the hashes in vcfg_plugins.ver.old first
// (VCFG_UPD_ERR_BACKUP_BAD, nothing changed, when one does not match). Returns VCFG_UPD_OK on
// success, VCFG_UPD_ERR_NO_PREVIOUS if no .old set exists. The restored set remembers the seq it
// was rolled back from (skip_seq) so that build is offered, not pushed, at the next start.
int vcfg_update_rollback(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops,
                         char *restored_ver_out, size_t ver_cap);

// Clear .new / .old / version tags when reinstalling plugins from the PKG.
int vcfg_update_on_pkg_reinstall(const VcfgUpdateEnv *env, const VcfgUpdateOps *ops);

// Safety net (launcher start, after an update): which installed titles started with `version` (boot-<CUSA>.txt
// in log_dir) and did not reach their first frame (no_frame), or reached it but left a late60 / pro_try strike
// of this version (fg_short: frame generation stopped before 600 good frames). Returns 1 when any title is bad.
// Read only; the launcher OFFERS the rollback, it never rolls back by itself.
typedef struct {
    int  started;        // titles whose last start ran `version`
    int  no_frame;       // ... of them: the start never showed a frame
    int  fg_short;       // ... of them: a strike of this version is on the disk
    int  bad;            // no_frame + fg_short
    char first_bad[16];  // first bad CUSA id
} VcfgUpdHealth;
int vcfg_update_health(const char *log_dir, const char *version, const char *const *titles, int ntitles,
                       VcfgUpdHealth *out);

// Incremental HTTP/1.1 response parser used by vcfg_update_http_get_builtin()
// (exposed so host tests and ASan/UBSan fuzzers exercise the exact production parser).
typedef struct {
    char               hbuf[4096];
    size_t             hlen;
    int                got_hdr;
    int                has_cl;
    uint64_t           content_length;
    size_t             max_bytes;
    size_t             body_got;
    VcfgUpdHttpWriteCb write_cb;
    void              *write_ud;
} VcfgHttpParser;

void vcfg_update_http_parser_init(VcfgHttpParser *p, size_t max_bytes,
                                  VcfgUpdHttpWriteCb write_cb, void *write_ud);
int  vcfg_update_http_parser_feed(VcfgHttpParser *p, const uint8_t *data, size_t len);
int  vcfg_update_http_parser_finish(const VcfgHttpParser *p);

// Built-in privacy-strict HTTP/1.1 GET (finishes immediately once Content-Length arrives).
extern int g_vcfg_upd_net_line, g_vcfg_upd_net_errno;   // last network failure (source line, errno)
int vcfg_update_http_get_builtin(void *ctx, const char *host, int port, const char *path,
                                 size_t max_bytes, int timeout_ms,
                                 VcfgUpdHttpWriteCb write_cb, void *write_ud,
                                 size_t *out_bytes);
