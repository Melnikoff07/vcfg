// Descriptor helpers and the mode 8 table / work memory layout. Shared by main.c and the x86 test harness
// (tools/emu), so the harness checks exactly the descriptors the plugin builds.
#pragma once
#include <stdint.h>

// A22: image data format of every T# built here (10 = 8_8_8_8; 8 = 10_10_10_2 for VideoOut A2R10G10B10, X in the low
// bits like B of A8R8G8B8). Set once from the game's VideoOut attribute before any job; default keeps A20 bytes.
static uint32_t g_a22_tfmt = 10u;
static inline void make_t(uint32_t *t, uint64_t a, uint32_t w, uint32_t h, uint32_t pitch, uint32_t tidx)
{
    t[0] = (uint32_t)(a >> 8);
    t[1] = (uint32_t)((a >> 40) & 0xFFu) | (g_a22_tfmt << 20);
    t[2] = (w - 1u) | ((h - 1u) << 14);
    t[3] = 4u | (5u << 3) | (6u << 6) | (7u << 9) | (tidx << 20) | (9u << 28);
    t[4] = (pitch - 1u) << 13;
    t[5] = t[6] = t[7] = 0;
}
static inline void make_v(uint32_t *v, uint64_t a, uint32_t nbytes)
{
    v[0] = (uint32_t)a; v[1] = (uint32_t)(a >> 32) & 0xFFFFu; v[2] = nbytes; v[3] = 0x00027FAC;
}

// work memory layout of mode 8 (GPU only; WC_GARLIC when it could be allocated so, see plugin_load)
#define W8_L1A 0x000000u   // 960x540 u8 luma, ping-pong A/B by frame parity
#define W8_L1B 0x07F000u
#define W8_L2A 0x0FE000u   // 480x270
#define W8_L2B 0x11E000u
#define W8_L3A 0x13E000u   // 240x135
#define W8_L3B 0x146000u
#define W8_V3  0x14E000u   // 30x17 packed int16 x2 (L3 px); 8.5: +2048: u8[60x34] anchor history (fgs8)
#define W8_V2  0x14F000u   // 60x34 packed int16 x2 (L2 px)
#define W8_FA  0x151000u   // 120x68 float2, full-res px, mid grid (ping-pong: current / previous frame)
#define W8_FB  0x161000u
#define W8_MISC 0x171000u  // [0] scene-change count, [1] t, [2..3] luma sums by parity, [4..5] dominant motion (gm8),
                           // [6] foreground L2 blocks (fgs8), [7] fade decision (me1)
#define W8_S2  0x172000u   // 60x34 u32: L2 SAD of the best | SAD of the zero vector << 16 (me2)
#define W8_GK  0x174000u   // 120x68 u32: foreground splat keys (fgs8; zeroed by pyr8)
#define W8_FT  0x17C000u   // 120x68 float2: raw me1 field, filtered by mf8 into F cur (8.3)
#define W8_END 0x18C000u

// table read by the mode 8 shaders (offsets are hard-coded in shaders/*8.ll and me*.ll)
#define WA(off) ((uint64_t)(uintptr_t)(work + (off)))
static inline void fill_table8_wh(uint32_t *tb, uint64_t P, uint64_t C, uint64_t M, uint32_t w, uint32_t h,
                                  uint32_t pitch, uint32_t tidx, uint32_t r, uint32_t mid_idx, uint32_t flags,
                                  uint8_t *work, volatile uint32_t *mon, volatile uint32_t *stats)
{
    make_t(tb + 0, P, w, h, pitch, tidx);                            // +0x00 T#prev
    make_t(tb + 8, C, w, h, pitch, tidx);                            // +0x20 T#cur
    make_t(tb + 16, M, w, h, pitch, tidx);                           // +0x40 T#out
    // +0x60 S#: clamp-to-edge x/y/z, FORCE_UNNORMALIZED, bilinear mag/min, no mips
    tb[24] = 2u | (2u << 3) | (2u << 6) | (1u << 15); tb[25] = 0; tb[26] = (1u << 20) | (1u << 22); tb[27] = 0;
    // +0x70 consts; tb[29] holds mid_idx | (t_override_q16 << 16); flags: bit 0 adaptive phase, bit 1 FG off,
    // bit 2 debug marker, bit 3 'k', bit 4 'g', bit 5 'L', bit 6 'T', bit 7 'M', bit 8 'G', bit 9 'P', bit 10 'S', bit 11 'b'
    tb[28] = r; tb[29] = mid_idx; tb[30] = flags; tb[31] = g_hud_packed;
    if (work) {
        // buffers get 16 bytes of slack: me*.ll read 12 bytes at an aligned-down row start
        make_v(tb + 32, WA(r ? W8_L1B : W8_L1A), 960 * 540 + 16);       // +0x80 L1 cur
        make_v(tb + 36, WA(r ? W8_L1A : W8_L1B), 960 * 540 + 16);       // +0x90 L1 prev
        make_v(tb + 40, WA(r ? W8_L2B : W8_L2A), 480 * 270 + 16);       // +0xA0 L2 cur
        make_v(tb + 44, WA(r ? W8_L2A : W8_L2B), 480 * 270 + 16);       // +0xB0 L2 prev
        make_v(tb + 48, WA(r ? W8_L3B : W8_L3A), 240 * 135 + 16);       // +0xC0 L3 cur
        make_v(tb + 52, WA(r ? W8_L3A : W8_L3B), 240 * 135 + 16);       // +0xD0 L3 prev
        make_v(tb + 56, WA(W8_V3), 4096);                               // +0xE0 V3 (2040 B) + anchor history at +2048 (8.5)
        make_v(tb + 60, WA(W8_V2), 60 * 34 * 4);                        // +0xF0 V2
        make_v(tb + 64, WA(r ? W8_FB : W8_FA), 120 * 68 * 8);           // +0x100 F cur
        make_v(tb + 68, WA(r ? W8_FA : W8_FB), 120 * 68 * 8);           // +0x110 F prev
        make_v(tb + 72, WA(W8_MISC), 32);                               // +0x120 misc
        make_v(tb + 80, WA(W8_S2), 60 * 34 * 4);                        // +0x140 S2
        make_v(tb + 84, WA(W8_GK), 120 * 68 * 4);                       // +0x150 GK
        make_v(tb + 96, WA(W8_FT), 120 * 68 * 8);                       // +0x180 FT: raw me1 field (me1 -> mf8)
    } else {
        // No work memory (never allocated, or returned after the late_dm give-up): zero V#s (0 records, reads give 0)
        // so no table keeps a pointer to freed DirectMemory. The mon (+0x130) and stats (+0x170) slots are left alone.
        for (int i = 32; i < 76; i++) tb[i] = 0;                    // +0x80..+0x12C L1/L2/L3/V3/V2/F/misc
        for (int i = 80; i < 92; i++) tb[i] = 0;                    // +0x140..+0x16C S2/GK/+0x160
        for (int i = 96; i < 100; i++) tb[i] = 0;                   // +0x180 FT
    }
    if (mon)   make_v(tb + 76, (uint64_t)(uintptr_t)mon, 16);           // +0x130 monitor values (CPU written)
    if (stats) make_v(tb + 92, (uint64_t)(uintptr_t)stats, 32);         // +0x170 frame statistics (phase8 -> CPU)
}

static inline void fill_table8(uint32_t *tb, uint64_t P, uint64_t C, uint64_t M, uint32_t pitch, uint32_t tidx, uint32_t r,
                               uint32_t mid_idx, uint32_t flags, uint8_t *work, volatile uint32_t *mon,
                               volatile uint32_t *stats)
{
    fill_table8_wh(tb, P, C, M, 1920, 1080, pitch, tidx, r, mid_idx, flags, work, mon, stats);
}
#undef WA

// ---- v1.15/v1.16: RCAS + Enhance AA + OSD overlay + FG Fast second mid-frame slot layout ----
#define FONT8_OFF    0x0600u   // in g_gpu (after rect_code at 0x0400..0x053F, below MON_OFF 0x0E00): 96 * 8 = 768 B
#define SLOT_TB2_OFF 0x0000u   // in each slotb (0x000..0x22F): second descriptor table for FG Fast 3-step mid2
#define SLOT_FB2_OFF 0x0280u   // in each slotb (0x280..0x37F): 64-dword flip command buffer for FG Fast mid2
#define OSD_SLOT_OFF 0x0400u   // in each slotb (0x400..0x63F): 64 B styles (16 rows) + 512 B chars (16x32)

static const uint32_t g_font8x8[192] = {
    0x00000000u, 0x00000000u, /* 0x20 ' ' */ 0x183C3C18u, 0x00180018u, /* 0x21 '!' */
    0x00246666u, 0x00000000u, /* 0x22 '"' */ 0x7E363600u, 0x0036367Eu, /* 0x23 '#' */
    0x307C6018u, 0x00183E06u, /* 0x24 '$' */ 0x180CC662u, 0x00466330u, /* 0x25 '%' */
    0x386C3800u, 0x003B6E76u, /* 0x26 '&' */ 0x00301818u, 0x00000000u, /* 0x27 ''' */
    0x30180C06u, 0x00060C18u, /* 0x28 '(' */ 0x0C183060u, 0x00603018u, /* 0x29 ')' */
    0xFF3C6600u, 0x0000663Cu, /* 0x2A '*' */ 0x7E181800u, 0x00001818u, /* 0x2B '+' */
    0x00000000u, 0x30181800u, /* 0x2C ',' */ 0x7E000000u, 0x00000000u, /* 0x2D '-' */
    0x00000000u, 0x00181800u, /* 0x2E '.' */ 0x180C0603u, 0x00C06030u, /* 0x2F '/' */
    0x766E663Cu, 0x003C667Eu, /* 0x30 '0' */ 0x18183818u, 0x007E1818u, /* 0x31 '1' */
    0x0C06663Cu, 0x007E6030u, /* 0x32 '2' */ 0x1C06663Cu, 0x003C6606u, /* 0x33 '3' */
    0x6C3C1C0Cu, 0x000C7E6Cu, /* 0x34 '4' */ 0x7C60607Eu, 0x003C6606u, /* 0x35 '5' */
    0x7C60603Cu, 0x003C6666u, /* 0x36 '6' */ 0x180C667Eu, 0x00303030u, /* 0x37 '7' */
    0x3C66663Cu, 0x003C6666u, /* 0x38 '8' */ 0x3E66663Cu, 0x003C0606u, /* 0x39 '9' */
    0x00181800u, 0x00181800u, /* 0x3A ':' */ 0x00181800u, 0x30181800u, /* 0x3B ';' */
    0x6030180Cu, 0x000C1830u, /* 0x3C '<' */ 0x007E0000u, 0x00007E00u, /* 0x3D '=' */
    0x060C1830u, 0x0030180Cu, /* 0x3E '>' */ 0x0C06663Cu, 0x00180018u, /* 0x3F '?' */
    0x6E66663Cu, 0x003C606Eu, /* 0x40 '@' */ 0x66663C18u, 0x0066667Eu, /* 0x41 'A' */
    0x7C66667Cu, 0x007C6666u, /* 0x42 'B' */ 0x6060663Cu, 0x003C6660u, /* 0x43 'C' */
    0x66666C78u, 0x00786C66u, /* 0x44 'D' */ 0x7860607Eu, 0x007E6060u, /* 0x45 'E' */
    0x7860607Eu, 0x00606060u, /* 0x46 'F' */ 0x6060663Cu, 0x003E666Eu, /* 0x47 'G' */
    0x7E666666u, 0x00666666u, /* 0x48 'H' */ 0x1818183Cu, 0x003C1818u, /* 0x49 'I' */
    0x0606061Eu, 0x003C6666u, /* 0x4A 'J' */ 0x786C6666u, 0x0066666Cu, /* 0x4B 'K' */
    0x60606060u, 0x007E6060u, /* 0x4C 'L' */ 0xDBFFFFC3u, 0x00C3C3C3u, /* 0x4D 'M' */
    0x7E766666u, 0x00666E7Eu, /* 0x4E 'N' */ 0x6666663Cu, 0x003C6666u, /* 0x4F 'O' */
    0x7C66667Cu, 0x00606060u, /* 0x50 'P' */ 0x6666663Cu, 0x003D666Au, /* 0x51 'Q' */
    0x7C66667Cu, 0x0066666Cu, /* 0x52 'R' */ 0x3C60663Cu, 0x003C6606u, /* 0x53 'S' */
    0x1818187Eu, 0x00181818u, /* 0x54 'T' */ 0x66666666u, 0x003C6666u, /* 0x55 'U' */
    0x66666666u, 0x00183C66u, /* 0x56 'V' */ 0xDBC3C3C3u, 0x0066FFDBu, /* 0x57 'W' */
    0x183C6666u, 0x0066663Cu, /* 0x58 'X' */ 0x183C6666u, 0x00181818u, /* 0x59 'Y' */
    0x180C067Eu, 0x007E6030u, /* 0x5A 'Z' */ 0x3030303Cu, 0x003C3030u, /* 0x5B '[' */
    0x183060C0u, 0x0003060Cu, /* 0x5C '\' */ 0x0C0C0C3Cu, 0x003C0C0Cu, /* 0x5D ']' */
    0x00663C18u, 0x00000000u, /* 0x5E '^' */ 0x00000000u, 0xFF000000u, /* 0x5F '_' */
    0x000C1830u, 0x00000000u, /* 0x60 '`' */ 0x3E063C00u, 0x003E6666u, /* 0x61 'a' */
    0x667C6060u, 0x007C6666u, /* 0x62 'b' */ 0x60663C00u, 0x003C6660u, /* 0x63 'c' */
    0x663E0606u, 0x003E6666u, /* 0x64 'd' */ 0x7E663C00u, 0x003C6060u, /* 0x65 'e' */
    0x7C30301Cu, 0x00303030u, /* 0x66 'f' */ 0x66663E00u, 0x7C063E66u, /* 0x67 'g' */
    0x667C6060u, 0x00666666u, /* 0x68 'h' */ 0x18380018u, 0x003C1818u, /* 0x69 'i' */
    0x0C1C000Cu, 0x386C0C0Cu, /* 0x6A 'j' */ 0x6C666060u, 0x00666C78u, /* 0x6B 'k' */
    0x18181838u, 0x003C1818u, /* 0x6C 'l' */ 0xFFDB6600u, 0x00C3C3DBu, /* 0x6D 'm' */
    0x66667C00u, 0x00666666u, /* 0x6E 'n' */ 0x66663C00u, 0x003C6666u, /* 0x6F 'o' */
    0x66667C00u, 0x60607C66u, /* 0x70 'p' */ 0x66663E00u, 0x06063E66u, /* 0x71 'q' */
    0x60665C00u, 0x00606060u, /* 0x72 'r' */ 0x3C603E00u, 0x007C0606u, /* 0x73 's' */
    0x30307C30u, 0x001C3030u, /* 0x74 't' */ 0x66666600u, 0x003E6666u, /* 0x75 'u' */
    0x66666600u, 0x00183C66u, /* 0x76 'v' */ 0xDBC3C300u, 0x0066FFDBu, /* 0x77 'w' */
    0x3C666600u, 0x0066663Cu, /* 0x78 'x' */ 0x66666600u, 0x7C063E66u, /* 0x79 'y' */
    0x180C7E00u, 0x007E3018u, /* 0x7A 'z' */ 0x3018180Eu, 0x000E1818u, /* 0x7B '{' */
    0x00181818u, 0x00181818u, /* 0x7C '|' */ 0x0C181870u, 0x00701818u, /* 0x7D '}' */
    0x006CD870u, 0x00000000u, /* 0x7E '~' */ 0x7E7E7E7Eu, 0x007E7E7Eu  /* 0x7F block */
};

static inline void fill_table8_ext(uint32_t *tb, uint8_t *gpu, uint8_t *slotb,
                                   uint32_t rcas_con_bits, uint32_t rcas_flags,
                                   uint32_t osd_xy, uint32_t osd_wh)
{
    make_v(tb + 128, (uint64_t)(uintptr_t)(gpu + FONT8_OFF), 96 * 8);         // +0x200 V#font
    make_v(tb + 132, (uint64_t)(uintptr_t)(slotb + OSD_SLOT_OFF), 64 + 512);  // +0x210 V#osd
    tb[136] = rcas_con_bits;                                                  // +0x220 rcas_con (float bits)
    tb[137] = rcas_flags;                                                     // +0x224 rcas_flags (bit 0=mid, 1=cur, 2..3=enh_mode)
    tb[138] = osd_xy;                                                         // +0x228 osd_xy (x0 | y0 << 16)
    tb[139] = osd_wh;                                                         // +0x22C osd_wh (cols | rows<<8 | alpha<<16 | flags<<24)
}
