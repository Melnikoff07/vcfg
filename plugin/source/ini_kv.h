// ini_kv.h - "key = int" line parser of the INI readers (profile / config files). Header-only, pure C:
// included by main.c and by the libFuzzer harness tools/fuzz/ini_kv_fuzz.c.
#pragma once
#include <stddef.h>
#include <stdint.h>

static int ini_parse_kv_int(const char *s, char *key, size_t key_cap, int *val_out)
{
    while (*s == ' ' || *s == '\t') s++;
    size_t k = 0;
    while (*s && *s != '=' && *s != ' ' && *s != '\t' && *s != '\r' && *s != '\n') {
        if (k + 1u < key_cap) key[k++] = *s;
        s++;
    }
    key[k] = 0;
    if (k == 0) return 0;
    while (*s == ' ' || *s == '\t') s++;
    if (*s != '=') return 0;
    s++;
    while (*s == ' ' || *s == '\t') s++;
    int neg = 0;
    if (*s == '-' || *s == '+') { neg = (*s == '-'); s++; }
    if (*s < '0' || *s > '9') return 0;
    int64_t v = 0;
    while (*s >= '0' && *s <= '9') {
        v = v * 10 + (*s - '0');
        if (v > 0x7FFFFFFFLL) v = 0x7FFFFFFFLL;
        s++;
    }
    *val_out = (int)(neg ? -v : v);
    return 1;
}
