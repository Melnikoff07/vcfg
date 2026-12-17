// libFuzzer harness: ini_parse_kv_int (plugin/source/ini_kv.h; the classic/source copy is byte-identical and is
// checked by the same harness when built with -Iclassic/source). Input = one INI line (NUL-terminated copy, as the
// readers pass it). key buffer is 32 bytes like every production caller.
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "ini_kv.h"

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
    char *s = (char *)malloc(size + 1);
    if (!s) return 0;
    memcpy(s, data, size);
    s[size] = 0;
    char key[32];                       // exact-size stack array: ASan catches key[] overflow
    int v = 0x5A5A5A5A;
    int rc = ini_parse_kv_int(s, key, sizeof(key), &v);
    if (rc && (!key[0] || strlen(key) >= sizeof(key))) abort();
    // a key capacity of 1..N must also never write outside the buffer (key_cap 0 is a caller contract violation)
    for (size_t cap = 1; cap <= 4; cap++) {
        char *k2 = (char *)malloc(cap);
        int v2;
        (void)ini_parse_kv_int(s, k2, cap, &v2);
        free(k2);
    }
    free(s);
    return 0;
}
