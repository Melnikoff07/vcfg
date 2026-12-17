// libFuzzer harness: HTTP/1.1 response parser of the update client (vcfg_update_http_parser_*).
// Input: byte0 = max_bytes selector, byte1 = chunk size selector (the stream is fed in pieces to hit the
// header-split / body-split paths), rest = response bytes. Every piece is its own exact-size heap block.
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "update_client.h"

typedef struct { size_t got; } Sink;
static int sink_cb(void *ud, const uint8_t *d, size_t n)
{
    Sink *s = (Sink *)ud;
    volatile uint8_t acc = 0;
    for (size_t i = 0; i < n; i++) acc ^= d[i];   // touch every byte: ASan checks the range
    (void)acc;
    s->got += n;
    return 0;
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
    if (size < 2) return 0;
    static const size_t caps[8] = { 0, 1, 16, 100, 4096, 65536, 1u << 20, (size_t)1 << 40 };
    size_t max_bytes = caps[data[0] & 7];
    size_t step = (size_t)data[1] + 1;
    data += 2; size -= 2;
    VcfgHttpParser p;
    Sink sink = { 0 };
    vcfg_update_http_parser_init(&p, max_bytes, sink_cb, &sink);
    int rc = 0;
    for (size_t off = 0; off < size && rc == 0; ) {
        size_t n = size - off < step ? size - off : step;
        uint8_t *piece = (uint8_t *)malloc(n);
        if (!piece) return 0;
        memcpy(piece, data + off, n);
        rc = vcfg_update_http_parser_feed(&p, piece, n);
        free(piece);
        off += n;
    }
    if (rc == 0) (void)vcfg_update_http_parser_finish(&p);
    if (sink.got != p.body_got) abort();
    if (p.body_got > max_bytes) abort();
    if (p.has_cl && (uint64_t)p.body_got > p.content_length) abort();
    return 0;
}
