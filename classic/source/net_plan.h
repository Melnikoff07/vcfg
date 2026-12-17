#pragma once
#include <stdint.h>
#include "net_shaders.h"
#include "net_weights.h"
// Requires the documented real-weight memcpy in net_time.h. Default random initialization is invalid.
#define NET_REAL_WEIGHTS 1
#define NET_W_BYTES 258048u
#define NET_POOL_VW 28835840u
#define NET_NPASS 41
#define NET_NV 57
#define NET_NT 3
#define NET_POOL_SIZE 29360128u
_Static_assert(0x50 + NET_NV*16 <= 0x400, "V# overlaps T#");
static const struct { uint32_t pool, size, word3; } k_net_v[NET_NV] = {
  { 0u, 106080u, 0x27FACu }, // V#0: jointstat_130560
  { 131072u, 1664u, 0x27FACu }, // V#1: jointstat_2040
  { 29097984u, 12u, 0x27FACu }, // V#2: sum0_32
  { 29163520u, 12u, 0x27FACu }, // V#3: var0_32
  { 29229056u, 12u, 0x27FACu }, // V#4: sum1_32
  { 29294592u, 12u, 0x27FACu }, // V#5: var1_32
  { 19922944u, 2088960u, 0x27FACu }, // V#6: warm_history
  { 22020096u, 2088960u, 0x27FACu }, // V#7: pa4
  { 5898240u, 522240u, 0x27FACu }, // V#8: pa8
  { 524288u, 130560u, 0x27FACu }, // V#9: pa16
  { 24117248u, 2088960u, 0x27FACu }, // V#10: pb4
  { 6422528u, 522240u, 0x27FACu }, // V#11: pb8
  { 655360u, 130560u, 0x27FACu }, // V#12: pb16
  { 786432u, 130560u, 0x27FACu }, // V#13: cand_z
  { 917504u, 130560u, 0x27FACu }, // V#14: cand_adv
  { 0u, 228480u, 0x27FACu }, // V#15: cand_diff
  { 262144u, 228480u, 0x27FACu }, // V#16: cand_cost
  { 7208960u, 130560u, 0x27FACu }, // V#17: warm_seed
  { 6946816u, 261120u, 0x27FACu }, // V#18: warp16
  { 3145728u, 2741760u, 0x27FACu }, // V#19: sad16
  { 0u, 3133440u, 0x27FACu }, // V#20: features16
  { 3145728u, 1044480u, 0x27FACu }, // V#21: first16
  { 0u, 1044480u, 0x27FACu }, // V#22: res16_0
  { 1048576u, 1044480u, 0x27FACu }, // V#23: res16_1
  { 0u, 1044480u, 0x27FACu }, // V#24: res16_2
  { 1048576u, 261120u, 0x27FACu }, // V#25: head16
  { 0u, 130560u, 0x27FACu }, // V#26: flow16
  { 131072u, 32640u, 0x27FACu }, // V#27: mask16
  { 9961472u, 522240u, 0x27FACu }, // V#28: upflow8
  { 10485760u, 130560u, 0x27FACu }, // V#29: upmask8
  { 8912896u, 1044480u, 0x27FACu }, // V#30: warp8
  { 5242880u, 3655680u, 0x27FACu }, // V#31: sad8
  { 0u, 5222400u, 0x27FACu }, // V#32: features8
  { 5242880u, 2611200u, 0x27FACu }, // V#33: first8
  { 0u, 2611200u, 0x27FACu }, // V#34: res8_0
  { 2621440u, 2611200u, 0x27FACu }, // V#35: res8_1
  { 0u, 2611200u, 0x27FACu }, // V#36: res8_2
  { 2621440u, 1044480u, 0x27FACu }, // V#37: head8
  { 0u, 522240u, 0x27FACu }, // V#38: flow8
  { 524288u, 130560u, 0x27FACu }, // V#39: mask8
  { 26214400u, 2088960u, 0x27FACu }, // V#40: upflow4
  { 28311552u, 522240u, 0x27FACu }, // V#41: upmask4
  { 12582912u, 4177920u, 0x27FACu }, // V#42: warp4
  { 16777216u, 3133440u, 0x67FACu }, // V#43: sad4
  { 0u, 12533760u, 0x27FACu }, // V#44: features4
  { 12582912u, 6266880u, 0x27FACu }, // V#45: first4
  { 0u, 6266880u, 0x27FACu }, // V#46: res4_0
  { 6291456u, 6266880u, 0x27FACu }, // V#47: res4_1
  { 0u, 4177920u, 0x27FACu }, // V#48: head4
  { 4194304u, 2088960u, 0x27FACu }, // V#49: flow4
  { 12582912u, 522240u, 0x27FACu }, // V#50: mask4
  { 19791872u, 32u, 0x27FACu }, // V#51: align8
  { 16646144u, 1044480u, 0x67FACu }, // V#52: tf0
  { 17694720u, 1044480u, 0x67FACu }, // V#53: tf1
  { 18743296u, 1044480u, 0x67FACu }, // V#54: tf2
  { 0u, 16588800u, 0x67FACu }, // V#55: output
  { 28835840u, 258048u, 0x27FACu }, // V#56: vweights
};
static const struct { uint32_t pool, w, h; } k_net_t[NET_NT] = {
  { 16646144u, 480u, 272u },
  { 17694720u, 480u, 272u },
  { 18743296u, 480u, 272u },
};
static const struct { const char *name; const uint32_t *code; uint32_t nwords, rsrc1, rsrc2, gx, gy, chain; } k_net_pass[NET_NPASS] = {
  { "jointstat_130560", net8_000_jointstat_130560, 256u, 0x2F0107u, 0x84u, 32u, 1u, 0u },
  { "jointstat_2040", net8_001_jointstat_2040, 256u, 0x2F008Bu, 0x84u, 1u, 1u, 0u },
  { "jointstat_32", net8_002_jointstat_32, 192u, 0x2F0108u, 0x84u, 1u, 1u, 0u },
  { "pa4+pb4", net8_003_pa4, 896u, 0x2F01C7u, 0x184u, 60u, 34u, 0u },
  { "pa8+pb8", net8_004_pa8, 192u, 0x2F00C3u, 0x184u, 30u, 17u, 0u },
  { "pa16+pb16+cand_z", net8_005_pa16, 640u, 0x2F0104u, 0x84u, 128u, 1u, 0u },
  { "cand_adv+cand_diff_1+cand_diff_2+cand_diff_3+cand_diff_4+cand_diff_5+cand_diff_6", net8_010_cand_adv, 1280u, 0x2F0108u, 0x84u, 128u, 1u, 0u },
  { "cand_diff_0", net8_011_cand_diff_0, 256u, 0x2F00C5u, 0x84u, 128u, 1u, 0u },
  { "cand_cost_0", net8_018_cand_cost_0, 832u, 0x2F0107u, 0x84u, 128u, 1u, 0u },
  { "warm_seed", net8_019_warm_seed, 320u, 0x2F0103u, 0x84u, 128u, 1u, 0u },
  { "warp16", net8_020_warp16, 256u, 0x2F00C8u, 0x84u, 128u, 1u, 0u },
  { "sad16_loop", net8_021_sad16_loop, 128u, 0x2F0083u, 0x84u, 128u, 1u, 0u },
  { "features16_cost_loop", net8_022_features16_cost_loop, 512u, 0x2F014Bu, 0x84u, 128u, 1u, 0u },
  { "first16_0", net8_023_first16_0, 448u, 0x2F014Bu, 0x84u, 128u, 1u, 0u },
  { "res16_0_0", net8_024_res16_0_0, 576u, 0x2F014Bu, 0x84u, 128u, 1u, 0u },
  { "res16_1_0", net8_025_res16_1_0, 576u, 0x2F014Bu, 0x84u, 128u, 1u, 0u },
  { "res16_2_0", net8_026_res16_2_0, 576u, 0x2F014Bu, 0x84u, 128u, 1u, 0u },
  { "head16_0", net8_027_head16_0, 192u, 0x2F0144u, 0x84u, 128u, 1u, 0u },
  { "flow16+mask16", net8_028_flow16, 128u, 0x2F00C2u, 0x84u, 128u, 1u, 0u },
  { "upflow8+upmask8", net8_030_upflow8, 192u, 0x2F00C6u, 0x184u, 30u, 17u, 0u },
  { "warp8", net8_032_warp8, 192u, 0x2F0088u, 0x184u, 30u, 17u, 0u },
  { "sad8_unrolled", net8_033_sad8_unrolled, 1088u, 0x2F008Au, 0x184u, 30u, 17u, 0u },
  { "features8_cost_loop", net8_034_features8_cost_loop, 448u, 0x2F014Bu, 0x184u, 30u, 17u, 0u },
  { "first8_0", net8_035_first8_0, 14720u, 0x2F0109u, 0x184u, 30u, 17u, 0u },
  { "res8_0_0", net8_036_res8_0_0, 8064u, 0x2F010Au, 0x184u, 30u, 17u, 0u },
  { "res8_1_0", net8_037_res8_1_0, 8064u, 0x2F010Au, 0x184u, 30u, 17u, 0u },
  { "res8_2_0", net8_038_res8_2_0, 8064u, 0x2F010Au, 0x184u, 30u, 17u, 0u },
  { "head8_0", net8_039_head8_0, 2560u, 0x2F0105u, 0x184u, 30u, 17u, 0u },
  { "flow8+mask8", net8_040_flow8, 128u, 0x2F00C2u, 0x184u, 30u, 17u, 0u },
  { "upflow4+upmask4", net8_042_upflow4, 192u, 0x2F00C6u, 0x184u, 60u, 34u, 0u },
  { "warp4", net8_044_warp4, 192u, 0x2F0088u, 0x184u, 60u, 34u, 0u },
  { "sad4_unrolled", net8_045_sad4_unrolled, 512u, 0x2F0084u, 0x184u, 60u, 34u, 0u },
  { "features4_cost_loop", net8_046_features4_cost_loop, 512u, 0x2F014Bu, 0x184u, 60u, 34u, 0u },
  { "first4_0", net8_047_first4_0, 5376u, 0x2F0107u, 0x184u, 60u, 34u, 0u },
  { "res4_0_0", net8_048_res4_0_0, 3136u, 0x2F0108u, 0x184u, 60u, 34u, 0u },
  { "res4_1_0", net8_049_res4_1_0, 3136u, 0x2F0108u, 0x184u, 60u, 34u, 0u },
  { "head4_0", net8_050_head4_0, 1600u, 0x2F0105u, 0x184u, 60u, 34u, 0u },
  { "flow4+mask4", net8_051_flow4, 128u, 0x2F00C2u, 0x184u, 60u, 34u, 0u },
  { "align8", net8_038_align8, 576u, 0x2F0102u, 0x84u, 1u, 1u, 0u },
  { "texprep8", net8_039_texprep8, 320u, 0x2F0183u, 0x184u, 60u, 34u, 0u },
  { "vb_texog8", net8_040_vb_texog8, 832u, 0x2C01C9u, 0x184u, 240u, 135u, 0u },
};
#define NET_WARM_GAIN 0.5
#define NET_WARM_POOL 19922944u
#define NET_WARM_BYTES 2088960u
