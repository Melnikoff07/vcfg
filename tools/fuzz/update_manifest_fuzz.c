// libFuzzer harness: vcfg_update_parse_manifest (launcher/src/update_client.c), the parser of the (signed, but
// parsed over plain HTTP before the signature check is relied on elsewhere) manifest.json.
// Input = raw manifest bytes. Copied to an exact-size heap block so ASan sees any read past `len`.
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "update_client.h"

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
    uint8_t *buf = (uint8_t *)malloc(size ? size : 1);
    if (!buf) return 0;
    if (size) memcpy(buf, data, size);
    VcfgUpdManifest m;
    memset(&m, 0xA5, sizeof(m));
    int rc = vcfg_update_parse_manifest(buf, size, &m);
    if (rc == VCFG_UPD_OK) {
        // invariants of a manifest that was accepted: all strings terminated, blob sizes in range
        if (!memchr(m.channel, 0, sizeof(m.channel)) || !memchr(m.version, 0, sizeof(m.version)) ||
            !memchr(m.changelog_en, 0, sizeof(m.changelog_en)) || !memchr(m.changelog_ru, 0, sizeof(m.changelog_ru)))
            abort();
        for (int i = 0; i < VCFG_UPD_NFILES; i++) {
            if (!memchr(m.files[i].name, 0, sizeof(m.files[i].name)) ||
                !memchr(m.files[i].sha256_hex, 0, sizeof(m.files[i].sha256_hex)))
                abort();
            if (m.files[i].size < VCFG_UPD_MIN_BLOB || m.files[i].size > VCFG_UPD_MAX_BLOB) abort();
        }
        (void)vcfg_update_download_bytes(&m);
    }
    free(buf);
    return 0;
}
