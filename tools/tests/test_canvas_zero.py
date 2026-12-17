#!/usr/bin/env python3
"""Execute the generated gfx700 LLVM IR for lk_features/lk_mix/zero_q (quarter grid)/screen_gather/lk_step
and verify numerical parity against numpy references, the guard ordering and the resets.
"""
import os
import re
import struct
import sys
import unittest
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "classic" / "canvas"))

from emit import BUFFER_BASE, EMITTERS, IR, TEXTURES  # noqa: E402
from graph import FULL_H, FULL_W, allocate, make_graph  # noqa: E402


def parse_llvm_const(tok: str):
    tok = tok.strip()
    if tok.startswith("0x") and len(tok) == 18:
        val = struct.unpack(">d", bytes.fromhex(tok[2:]))[0]
        return np.float32(val)
    if tok == "true":
        return True
    if tok == "false":
        return False
    if re.fullmatch(r"-?\d+", tok):
        return np.int32(int(tok))
    if re.fullmatch(r"-?\d+\.\d+(?:e[+-]?\d+)?", tok):
        return np.float32(float(tok))
    raise ValueError(f"Unknown constant token: {tok}")


class Gfx700IRWorkgroupVM:
    """Vectorized 64-lane interpreter for the LLVM IR emitted by classic/canvas/emit.py."""

    def __init__(self, ir_text: str, buffers: dict, idx_map: dict, textures: dict):
        self.ir_text = ir_text
        self.buffers = buffers
        self.idx_map = idx_map
        self.textures = textures
        self.blocks = {}
        self.block_order = []
        self._parse(ir_text)

    def _parse(self, ir_text: str):
        cur_name = None
        cur_lines = []
        in_func = False
        for raw in ir_text.splitlines():
            line = raw.strip()
            if not line or line.startswith(";"):
                continue
            if line.startswith("define "):
                in_func = True
                continue
            if not in_func:
                continue
            if line == "}":
                if cur_name is not None:
                    self.blocks[cur_name] = cur_lines
                break
            if line.endswith(":") and not line.startswith("%") and " " not in line:
                if cur_name is not None:
                    self.blocks[cur_name] = cur_lines
                cur_name = line[:-1]
                self.block_order.append(cur_name)
                cur_lines = []
            else:
                cur_lines.append(line)

    @staticmethod
    def _bilinear_sample(tex: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
        _, h, w = tex.shape
        fx = np.clip(u.astype(np.float32) * np.float32(w) - np.float32(0.5), 0.0, float(w - 1))
        fy = np.clip(v.astype(np.float32) * np.float32(h) - np.float32(0.5), 0.0, float(h - 1))
        x0 = np.floor(fx).astype(np.int32)
        y0 = np.floor(fy).astype(np.int32)
        x1 = np.minimum(x0 + 1, w - 1)
        y1 = np.minimum(y0 + 1, h - 1)
        wx = (fx - x0).astype(np.float32)
        wy = (fy - y0).astype(np.float32)
        c00 = tex[:, y0, x0]
        c10 = tex[:, y0, x1]
        c01 = tex[:, y1, x0]
        c11 = tex[:, y1, x1]
        top = c00 + (c10 - c00) * wx[None, :]
        bot = c01 + (c11 - c01) * wx[None, :]
        return (top + (bot - top) * wy[None, :]).astype(np.float32)

    def run_workgroup(self, gx: int, gy: int, storage: dict):
        tid = np.arange(64, dtype=np.int32)
        env = {
            "%gx": np.full(64, gx, dtype=np.int32),
            "%gy": np.full(64, gy, dtype=np.int32),
            "%tid": tid,
        }
        lds = np.zeros(4096, dtype=np.float32)
        rev_buf = {BUFFER_BASE + i * 16: name for name, i in self.idx_map.items()}
        rev_tex = {off: name for name, off in TEXTURES.items()}
        desc_map = {}

        def val(tok: str):
            tok = tok.strip()
            if tok in env:
                return env[tok]
            c = parse_llvm_const(tok)
            if isinstance(c, bool):
                return np.full(64, c, dtype=bool)
            return np.full(64, c, dtype=c.dtype)

        active = np.ones(64, dtype=bool)
        self._exec_block("entry", None, active, env, lds, desc_map, rev_buf, rev_tex, val, storage)

    def _exec_block(self, blk: str, prev_blk, active: np.ndarray, env: dict, lds: np.ndarray,
                    desc_map: dict, rev_buf: dict, rev_tex: dict, val, storage: dict, stop_at=None):
        if not np.any(active) or blk == stop_at:
            return
        lines = self.blocks[blk]
        phi_updates = {}
        i = 0
        while i < len(lines) and " = phi " in lines[i]:
            line = lines[i]
            lhs, rhs = line.split(" = phi ", 1)
            pairs = dict((b_name, v_tok) for v_tok, b_name in re.findall(r"\[\s*([^,\]]+)\s*,\s*%([A-Za-z0-9_]+)\s*\]", rhs))
            if isinstance(prev_blk, tuple):
                t_pred, f_pred, t_mask = prev_blk
                v_t = val(pairs[t_pred])
                v_f = val(pairs[f_pred])
                src_v = np.where(t_mask, v_t, v_f)
            else:
                src_v = val(pairs[prev_blk])
            cur = env.get(lhs, np.zeros_like(src_v))
            phi_updates[lhs] = np.where(active, src_v, cur)
            i += 1
        env.update(phi_updates)

        for line in lines[i:]:
            if line == "ret void":
                return
            if line == "call void @llvm.amdgcn.s.barrier()":
                continue
            if line.startswith("br label %"):
                target = line.split("%", 1)[1].strip()
                if target == stop_at:
                    return
                self._exec_block(target, blk, active, env, lds, desc_map, rev_buf, rev_tex, val, storage,
                                 stop_at=stop_at)
                return
            if line.startswith("br i1 "):
                m = re.match(r"br i1 (%[A-Za-z0-9_]+),label %([A-Za-z0-9_]+),label %([A-Za-z0-9_]+)", line)
                cond = val(m.group(1)).astype(bool)
                t_blk, f_blk = m.group(2), m.group(3)
                t_act = active & cond
                f_act = active & (~cond)
                if f_blk in ("after_halo", "after_erode", "after_erode_h", "after_erode_v",
                             "after_dilate_h", "after_weights", "after_rows", "sample", "render", "exit"):
                    if np.any(t_act):
                        self._exec_block(t_blk, blk, t_act, env, lds, desc_map, rev_buf, rev_tex, val, storage,
                                         stop_at=f_blk)
                    pred = (t_blk, blk, t_act) if (np.any(t_act) and np.any(f_act)) else (t_blk if np.any(t_act) else blk)
                    self._exec_block(f_blk, pred, active, env, lds, desc_map, rev_buf, rev_tex, val, storage,
                                     stop_at=stop_at)
                    return
                if np.any(t_act):
                    self._exec_block(t_blk, blk, t_act, env, lds, desc_map, rev_buf, rev_tex, val, storage,
                                     stop_at=stop_at)
                if np.any(f_act):
                    self._exec_block(f_blk, blk, f_act, env, lds, desc_map, rev_buf, rev_tex, val, storage,
                                     stop_at=stop_at)
                return
            self._exec_inst(line, active, env, lds, desc_map, rev_buf, rev_tex, val, storage)

    def _exec_inst(self, line: str, active: np.ndarray, env: dict, lds: np.ndarray,
                   desc_map: dict, rev_buf: dict, rev_tex: dict, val, storage: dict):
        m = re.match(r"(%d\d+)p = getelementptr i8,ptr addrspace\(4\) %tbl,i64 (\d+)", line)
        if m:
            desc_map[m.group(1)] = int(m.group(2))
            return
        if "load <" in line and "addrspace(4)" in line:
            return
        m = re.match(r"store float ([^,]+),ptr addrspace\(3\) (%v\d+),align 4", line)
        if m:
            v = val(m.group(1))
            idx = val(m.group(2))
            for lane in np.where(active)[0]:
                lds[int(idx[lane])] = np.float32(v[lane])
            return
        m = re.match(r"call void @llvm\.amdgcn\.raw\.buffer\.store\.v4f32\(<4 x float> (%v\d+),<4 x i32> (%d\d+),i32 ([^,]+),i32 0,i32 0\)", line)
        if m:
            v_tok, d_tok, off_tok = m.groups()
            arr = storage[rev_buf[desc_map[d_tok]]].reshape(-1)
            vec = env[v_tok]
            off = val(off_tok)
            for lane in np.where(active)[0]:
                pos = int(off[lane]) >> 2
                arr[pos:pos + 4] = vec[:, lane]
            return
        m = re.match(
            r"call void @llvm\.amdgcn\.raw\.buffer\.store\.(i16|f32)\((?:i16|float) ([^,]+),<4 x i32> (%d\d+),i32 ([^,]+),i32 0,i32 0\)",
            line,
        )
        if m:
            kind, v_tok, d_tok, off_tok = m.groups()
            buf_name = rev_buf[desc_map[d_tok]]
            arr = storage[buf_name].ravel()
            v = val(v_tok)
            off = val(off_tok)
            shift = 1 if kind == "i16" else 2
            for lane in np.where(active)[0]:
                pos = int(off[lane]) >> shift
                if kind == "i16":
                    arr[pos] = np.uint16(int(v[lane]) & 0xFFFF).view(np.float16)
                else:
                    arr[pos] = np.float32(v[lane])
            return
        m = re.match(
            r"call void @llvm\.amdgcn\.image\.store\.2d\.v4f32\.i32\(<4 x float> (%v\d+),i32 15,i32 ([^,]+),i32 ([^,]+),<8 x i32> (%d\d+),i32 0,i32 0\)",
            line,
        )
        if m:
            v_tok, x_tok, y_tok, d_tok = m.groups()
            tex_name = rev_tex[desc_map[d_tok]]
            vec = env[v_tok]
            xs = val(x_tok)
            ys = val(y_tok)
            tex = storage[tex_name]
            for lane in np.where(active)[0]:
                x_i, y_i = int(xs[lane]), int(ys[lane])
                if 0 <= x_i < tex.shape[2] and 0 <= y_i < tex.shape[1]:
                    tex[:, y_i, x_i] = vec[: tex.shape[0], lane]
            return

        lhs, rhs = line.split(" = ", 1)
        res = self._eval_rhs(rhs, env, lds, desc_map, rev_buf, rev_tex, val, storage)
        if isinstance(res, np.ndarray) and lhs in env:
            if res.ndim == 1:
                env[lhs] = np.where(active, res, env[lhs])
            elif res.ndim == 2:
                env[lhs] = np.where(active[None, :], res, env[lhs])
        else:
            env[lhs] = res

    def _eval_rhs(self, rhs: str, env: dict, lds: np.ndarray, desc_map: dict,
                  rev_buf: dict, rev_tex: dict, val, storage: dict):
        m = re.match(r"getelementptr \[720 x float\],ptr addrspace\(3\) @norms,i32 0,i32 (.+)", rhs)
        if m:
            return val(m.group(1))
        m = re.match(r"load float,ptr addrspace\(3\) (%v\d+),align 4", rhs)
        if m:
            idx = np.clip(val(m.group(1)), 0, 4095)
            return lds[idx]
        m = re.match(r"(add|sub|mul|urem|udiv|shl|lshr|and|or) (i32|i1) ([^,]+),(.+)", rhs)
        if m:
            op, typ, a_t, b_t = m.groups()
            a, b = val(a_t), val(b_t)
            if typ == "i1":
                return (a & b) if op == "and" else (a | b)
            au, bu = a.astype(np.uint32), b.astype(np.uint32)
            if op == "add":
                return (au + bu).astype(np.int32)
            if op == "sub":
                return (au - bu).astype(np.int32)
            if op == "mul":
                return (au * bu).astype(np.int32)
            if op == "urem":
                return (au % bu).astype(np.int32)
            if op == "udiv":
                return (au // bu).astype(np.int32)
            if op == "shl":
                return (au << bu).astype(np.int32)
            if op == "lshr":
                return (au >> bu).astype(np.int32)
            if op == "and":
                return (au & bu).astype(np.int32)
            if op == "or":
                return (au | bu).astype(np.int32)
        m = re.match(r"(fadd|fsub|fmul) float ([^,]+),(.+)", rhs)
        if m:
            op, a_t, b_t = m.groups()
            a, b = val(a_t).astype(np.float32), val(b_t).astype(np.float32)
            if op == "fadd":
                return np.float32(a + b)
            if op == "fsub":
                return np.float32(a - b)
            if op == "fmul":
                return np.float32(a * b)
        m = re.match(r"call float @llvm\.amdgcn\.fmad\.ftz\.f32\(float ([^,]+),float ([^,]+),float ([^)]+)\)", rhs)
        if m:
            a, b, c = (val(m.group(k)).astype(np.float32) for k in (1, 2, 3))
            return np.float32(a * b + c)
        m = re.match(r"call float @llvm\.(amdgcn\.rcp|exp2|fabs|sqrt)\.f32\(float ([^)]+)\)", rhs)
        if m:
            fn, a_t = m.groups()
            a = val(a_t).astype(np.float32)
            if fn == "amdgcn.rcp":
                return np.float32(1.0) / a
            if fn == "exp2":
                return np.exp2(np.clip(a, -126.0, 126.0)).astype(np.float32)
            if fn == "fabs":
                return np.abs(a).astype(np.float32)
            if fn == "sqrt":
                return np.sqrt(a).astype(np.float32)
        m = re.match(r"call float @llvm\.(minnum|maxnum)\.f32\(float ([^,]+),float ([^)]+)\)", rhs)
        if m:
            fn, a_t, b_t = m.groups()
            a, b = val(a_t).astype(np.float32), val(b_t).astype(np.float32)
            return np.minimum(a, b) if fn == "minnum" else np.maximum(a, b)
        m = re.match(r"call i32 @llvm\.(smin|smax)\.i32\(i32 ([^,]+),i32 ([^)]+)\)", rhs)
        if m:
            fn, a_t, b_t = m.groups()
            a, b = val(a_t).astype(np.int32), val(b_t).astype(np.int32)
            return np.minimum(a, b) if fn == "smin" else np.maximum(a, b)
        m = re.match(r"sitofp i32 ([^ ]+) to float", rhs)
        if m:
            return val(m.group(1)).astype(np.float32)
        m = re.match(r"fptrunc float ([^ ]+) to half", rhs)
        if m:
            return val(m.group(1)).astype(np.float16)
        m = re.match(r"fpext half ([^ ]+) to float", rhs)
        if m:
            return val(m.group(1)).astype(np.float32)
        m = re.match(r"bitcast half ([^ ]+) to i16", rhs)
        if m:
            return val(m.group(1)).astype(np.float16).view(np.uint16).astype(np.int32)
        m = re.match(r"bitcast i16 ([^ ]+) to half", rhs)
        if m:
            return val(m.group(1)).astype(np.uint16).view(np.float16)
        m = re.match(r"icmp (ult|eq) i32 ([^,]+),(.+)", rhs)
        if m:
            op, a_t, b_t = m.groups()
            a, b = val(a_t), val(b_t)
            if op == "ult":
                return a.astype(np.uint32) < b.astype(np.uint32)
            return a == b
        m = re.match(r"fcmp (oeq|une|ogt) float ([^,]+),(.+)", rhs)
        if m:
            op, a_t, b_t = m.groups()
            a, b = val(a_t).astype(np.float32), val(b_t).astype(np.float32)
            if op == "oeq":
                return a == b
            if op == "une":
                return a != b
            if op == "ogt":
                return a > b
        m = re.match(r"select i1 ([^,]+),(float|i32) ([^,]+),(?:float|i32) (.+)", rhs)
        if m:
            c_t, _, a_t, b_t = m.groups()
            return np.where(val(c_t).astype(bool), val(a_t), val(b_t))
        m = re.match(r"call (i16|float) @llvm\.amdgcn\.raw\.buffer\.load\.(?:i16|f32)\(<4 x i32> (%d\d+),i32 ([^,]+),i32 0,i32 0\)", rhs)
        if m:
            kind, d_tok, off_tok = m.groups()
            buf_name = rev_buf[desc_map[d_tok]]
            arr = storage[buf_name].ravel()
            off = val(off_tok)
            shift = 1 if kind == "i16" else 2
            idx = np.clip(off >> shift, 0, len(arr) - 1)
            if kind == "i16":
                return arr[idx].astype(np.float16).view(np.uint16).astype(np.int32)
            return arr[idx].astype(np.float32)
        m = re.match(
            r"call <4 x float> @llvm\.amdgcn\.image\.sample\.lz\.2d\.v4f32\.f32\(i32 \d+,float ([^,]+),float ([^,]+),<8 x i32> (%d\d+),<4 x i32> %d\d+,i1 false,i32 0,i32 0\)",
            rhs,
        )
        if m:
            u_t, v_t, d_tok = m.groups()
            tex_name = rev_tex[desc_map[d_tok]]
            out = self._bilinear_sample(storage[tex_name], val(u_t), val(v_t))
            if out.shape[0] < 4:
                pad = np.zeros((4 - out.shape[0], 64), dtype=np.float32)
                out = np.vstack([out, pad])
            return out
        m = re.match(
            r"call <4 x float> @llvm\.amdgcn\.image\.load\.2d\.v4f32\.i32\(i32 \d+,i32 ([^,]+),i32 ([^,]+),<8 x i32> (%d\d+),i32 0,i32 0\)",
            rhs,
        )
        if m:
            x_t, y_t, d_tok = m.groups()
            tex_name = rev_tex[desc_map[d_tok]]
            tex = storage[tex_name]
            xs = np.clip(val(x_t), 0, tex.shape[2] - 1)
            ys = np.clip(val(y_t), 0, tex.shape[1] - 1)
            out = tex[:, ys, xs].astype(np.float32)
            if out.shape[0] < 4:
                pad = np.zeros((4 - out.shape[0], 64), dtype=np.float32)
                out = np.vstack([out, pad])
            return out
        m = re.match(r"extractelement <4 x float> (%v\d+),i32 (\d+)", rhs)
        if m:
            return env[m.group(1)][int(m.group(2))]
        if rhs.startswith("insertelement <4 x float>"):
            m = re.match(r"insertelement <4 x float> (poison|undef|%v\d+),float ([^,]+),i32 (\d+)", rhs)
            base_t, v_t, c_t = m.groups()
            vec = np.zeros((4, 64), dtype=np.float32) if base_t in ("poison", "undef") else env[base_t].copy()
            vec[int(c_t)] = val(v_t)
            return vec
        raise ValueError(f"Unhandled IR RHS: {rhs}")


def box_2d_no_pad(x: np.ndarray, radius: int) -> np.ndarray:
    """Exact count_include_pad=False 2D box filter matching F.avg_pool2d(..., count_include_pad=False)."""
    _, h, w = x.shape
    cy = np.pad(x.astype(np.float64), ((0, 0), (1, 0), (0, 0)), mode="constant").cumsum(axis=1)
    ys = np.arange(h)
    y0 = np.maximum(0, ys - radius)
    y1 = np.minimum(h, ys + radius + 1)
    sy = (cy[:, y1, :] - cy[:, y0, :]) / (y1 - y0)[None, :, None]
    cx = np.pad(sy, ((0, 0), (0, 0), (1, 0)), mode="constant").cumsum(axis=2)
    xs = np.arange(w)
    x0 = np.maximum(0, xs - radius)
    x1 = np.minimum(w, xs + radius + 1)
    return ((cx[:, :, x1] - cx[:, :, x0]) / (x1 - x0)[None, None, :]).astype(np.float32)


def max_pool_edge(x: np.ndarray, size: int = 3) -> np.ndarray:
    r = size // 2
    p = np.pad(x, ((0, 0), (r, r), (r, r)), mode="edge")
    return np.maximum.reduce([p[:, dy : dy + x.shape[1], dx : dx + x.shape[2]] for dy in range(size) for dx in range(size)])


def zero_q_reference(costs: np.ndarray) -> np.ndarray:
    """box5 (count_include_pad=False) of |A-B|, |A(x+fA)-B(x+fB)| and the gradient level; hard step
    clamp((m-0.015)/0.010), texture gate 0.008, zero within 4 cells of the frame edge, min with the
    previous pair's stillness evidence (channel 3), then a 5x5 opening with replicated borders."""
    e0, en, tex = box_2d_no_pad(costs[:3].astype(np.float32), 2)
    raw = np.clip((en - e0 - 0.015) / 0.010, 0.0, 1.0) * np.clip((tex - 0.008) / 0.008, 0.0, 1.0)
    raw[:4, :] = 0; raw[-4:, :] = 0; raw[:, :4] = 0; raw[:, -4:] = 0
    w = np.minimum(raw, costs[3].astype(np.float32))[None].astype(np.float32)
    return max_pool_edge(-max_pool_edge(-w, 5), 5)[0], raw


QW, QH = 480, 270


class TestCanvasZeroIR(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.buffers, cls.steps = make_graph((64, 72, 56, 40, 24), (4, 8, 8, 8, 8), steady=True)
        allocate(cls.buffers)
        cls.idx = {name: i for i, name in enumerate(cls.buffers)}
        cls.step_map = {s["name"]: s for s in cls.steps}
        cls.vms = {}
        for name in ("lk_features", "lk_mix", "zero_q", "screen_gather", "lk_step1"):
            step = cls.step_map[name]
            ir = IR(cls.buffers, cls.idx)
            EMITTERS[step["kind"]](ir, step)
            cls.vms[name] = Gfx700IRWorkgroupVM(ir.finish(), cls.buffers, cls.idx, TEXTURES)

    def scene(self, evidence):
        """Still head under a moving field, foliage moving with its field, flat sky, a 2-cell still line
        inside foliage that moves by 3 cells. Runs lk_features, lk_mix and zero_q on the corner."""
        rng = np.random.default_rng(39)
        a4 = np.zeros((4, QH, QW), np.float32)
        b4 = np.zeros((4, QH, QW), np.float32)
        head = rng.uniform(0.15, 0.85, (3, 16, 16)).astype(np.float32)
        a4[:3, 0:16, 0:16] = head
        b4[:3, 0:16, 0:16] = head
        forest = rng.uniform(0.1, 0.9, (3, 16, 20)).astype(np.float32)
        a4[:3, 0:16, 16:32] = forest[:, :, :16]
        b4[:3, 0:16, 16:32] = forest[:, :, 4:20]
        a4[:3, 0:16, 32:48] = 0.7
        b4[:3, 0:16, 32:48] = 0.7
        line = rng.uniform(0.1, 0.9, (3, 16, 2)).astype(np.float32)
        wide = rng.uniform(0.1, 0.9, (3, 16, 51)).astype(np.float32)
        a4[:3, 0:16, 48:96] = wide[:, :, 3:]
        b4[:3, 0:16, 48:96] = wide[:, :, :48]
        a4[:3, 0:16, 70:72] = line
        b4[:3, 0:16, 70:72] = line
        a4, b4 = a4.astype(np.float16).astype(np.float32), b4.astype(np.float16).astype(np.float32)
        flow = np.zeros((4, 128, 256), np.float32)
        q = 256 / 480                            # quarter cells -> canvas field units
        flow[0, 0:10, 0:18] = 2.0 * q            # head and foliage get the foliage motion (+2/-2 cells)
        flow[2, 0:10, 0:18] = -2.0 * q
        flow[0, 0:10, 24:54] = -1.5 * q          # foliage around the line moves by 3 cells
        flow[2, 0:10, 24:54] = 1.5 * q
        storage = {
            "a4": a4, "b4": b4, "reset_flag": np.zeros(3, np.float32),
            "ga4": np.zeros((4, QH, QW), np.float16), "gb4": np.zeros((4, QH, QW), np.float16),
            "zero_cost4": np.zeros((4, QH, QW), np.float16),
            "zero_evidence4": np.full((1, QH, QW), evidence, np.float16),
            "lk_confidence": np.zeros((1, QH, QW), np.float16), "half2": np.zeros((2, QH, QW), np.float32),
            "flow": flow, "mask": np.full((1, 128, 256), 0.5, np.float32),
            "corrected_flow": np.zeros((4, QH, QW), np.float32), "zero_weight": np.zeros((1, QH, QW), np.float32),
        }
        lin = sorted({(QW * y + x) // 64 for y in range(0, 24) for x in range(0, 104)})
        for gx in lin:
            self.vms["lk_features"].run_workgroup(gx, 0, storage)
            self.vms["lk_mix"].run_workgroup(gx, 0, storage)
        storage["corrected"] = storage["corrected_flow"].reshape(-1, 4).T.reshape(4, QH, QW).copy()
        for gx in range(12):
            for gy in range(2):
                self.vms["zero_q"].run_workgroup(gx, gy, storage)
        return storage

    def test_01_quarter_zero_candidate_matches_reference_and_regions(self):
        """The IR matches the numpy reference; a still textured head fires, moving foliage, flat sky and a
        thin line do not; the new stillness evidence is max(raw weight, near-zero field)."""
        storage = self.scene(1.0)
        costs = storage["zero_cost4"].astype(np.float32)
        np.testing.assert_allclose(costs[3, :24, :104], 1.0)       # lk_mix copied the old evidence
        ref, raw = zero_q_reference(costs)
        w = storage["zero_weight"][0]
        np.testing.assert_allclose(w[:16, :96], ref[:16, :96], atol=2e-5)
        self.assertGreater(float(w[6:11, 6:11].min()), 0.98)      # still head under a moving field
        self.assertLess(float(w[3:13, 20:28].max()), 1e-3)        # foliage moving with its field
        self.assertEqual(float(w[3:13, 35:45].max()), 0.0)        # flat sky: texture gate
        self.assertLess(float(w[3:13, 66:76].max()), 0.1)         # 2-cell line removed by the opening
        self.assertGreater(float(raw[4:12, 66:76].max()), 0.3)    # ... which the choice alone keeps
        ev = storage["zero_evidence4"][0].astype(np.float32)
        self.assertGreater(float(ev[6:11, 6:11].min()), 0.98)     # head fired
        self.assertLess(float(ev[6:11, 20:28].max()), 0.05)       # foliage moved and did not fire
        self.assertGreater(float(ev[6:11, 36:44].min()), 0.98)    # sky: field ~0, still
        self.assertEqual(float(ev[0:4, 0:16].max()), 0.0)         # frame edge never fires, field moves

    def test_02_no_evidence_no_zero(self):
        """Without stillness evidence from the previous pair the candidate never fires."""
        storage = self.scene(0.0)
        self.assertEqual(float(storage["zero_weight"][0, :16, :96].max()), 0.0)
        self.assertGreater(float(storage["zero_evidence4"][0, 6:11, 6:11].astype(np.float32).min()), 0.98)

        # Ordering in screen_gather: guards first, then lerp(result, 0.5*(A+B), zero).
        A = np.zeros((3, FULL_H, FULL_W), np.float32)
        B = np.zeros((3, FULL_H, FULL_W), np.float32)
        A[:, 8, 8] = [0.80, 0.40, 0.20]
        B[:, 8, 8] = [0.75, 0.35, 0.15]
        hud = np.zeros((4, QH, QW), np.float32)
        hud[2:4, 0:4, 0:4] = 1.0
        corrected = np.zeros((4, QH, QW), np.float32)
        corrected[0, 0:8, 0:8] = 4.0
        corrected[2, 0:8, 0:8] = -4.0
        g = {"a": A, "b": B, "mid": np.zeros((4, FULL_H, FULL_W), np.float32), "corrected": corrected,
             "mask": np.full((1, 128, 256), 0.5, np.float32), "hud": hud, "reset_flag": np.zeros(3, np.float32),
             "zero": np.full((1, QH, QW), 0.6, np.float32)}
        self.vms["screen_gather"].run_workgroup((8 * FULL_W) // 64, 0, g)
        expected = A[:, 8, 8] + (0.5 * (A[:, 8, 8] + B[:, 8, 8]) - A[:, 8, 8]) * 0.6
        np.testing.assert_allclose(g["mid"][:3, 8, 8], expected, atol=1e-5)

    def test_02b_reset_clears_zero_weight_on_cold_hitch_cut_pause(self):
        """On pause (1), cut (2) and cold/hitch (3) zero_q writes 0 to the weight and the evidence,
        and screen_gather copies B."""
        rng = np.random.default_rng(40)
        A = np.zeros((3, FULL_H, FULL_W), np.float32)
        B = np.zeros((3, FULL_H, FULL_W), np.float32)
        B[:, 0, 0:64] = rng.uniform(0.1, 0.9, (3, 64)).astype(np.float32)
        for reason in (1.0, 2.0, 3.0):
            storage = {"reset_flag": np.array([reason, 0.0, 0.0], np.float32),
                       "zero_cost4": np.ones((4, QH, QW), np.float16),
                       "zero_evidence4": np.ones((1, QH, QW), np.float16),
                       "zero_weight": np.ones((1, QH, QW), np.float32)}
            for gx, gy in [(0, 0), (1, 0), (59, 33)]:
                self.vms["zero_q"].run_workgroup(gx, gy, storage)
            for name in ("zero_weight", "zero_evidence4"):
                self.assertEqual(float(np.abs(storage[name][0, 0:8, 0:16].astype(np.float32)).max()), 0.0)
                self.assertEqual(float(np.abs(storage[name][0, 264:270, 472:480].astype(np.float32)).max()), 0.0)
            g = {"a": A, "b": B, "mid": np.zeros((4, FULL_H, FULL_W), np.float32),
                 "corrected": np.zeros((4, QH, QW), np.float32), "mask": np.full((1, 128, 256), 0.5, np.float32),
                 "hud": np.zeros((4, QH, QW), np.float32), "reset_flag": np.array([reason, 0.0, 0.0], np.float32),
                 "zero": storage["zero_weight"]}
            self.vms["screen_gather"].run_workgroup(0, 0, g)
            np.testing.assert_allclose(g["mid"][:3, 0, 0:64], B[:, 0, 0:64], atol=0.0)


    def test_03_robust_lk_step_matches_cauchy_weighted_reference(self):
        """lk_step: Cauchy weight max(.2, 1/(1+(e/.03)^2)) per window point, sums normalised by the weight sum."""
        self.assertTrue(self.step_map["lk_step1"].get("robust"))
        rng = np.random.default_rng(41)
        h, w = 270, 480
        y = np.zeros((h, w), np.float32)
        y[:48, :64] = rng.uniform(0.1, 0.9, (48, 64)).astype(np.float32)
        y[:48, :64] = box_2d_no_pad(y[None, :48, :64], 1)[0]
        yb = np.roll(y, 1, axis=1).copy()
        yb[:20, 30:40] += 0.25  # outliers: a bright patch present only in B

        def feat(v):
            p = np.pad(v, 1, mode="edge")
            gx = (p[1:-1, 2:] - p[1:-1, :-2]) * 0.5
            gy = (p[2:, 1:-1] - p[:-2, 1:-1]) * 0.5
            return np.stack([v, gx, gy, np.zeros_like(v)]).astype(np.float16).astype(np.float32)

        ga, gb = feat(y), feat(yb)
        half = np.zeros((2, h, w), np.float32)
        half[0] = 0.4
        storage = {"ga4": ga, "gb4": gb, "half0": half.copy(), "half1": np.zeros((2, h, w), np.float32),
                   "reset_flag": np.zeros(3, np.float32)}
        for gx in range(8):
            for gy in range(6):
                self.vms["lk_step1"].run_workgroup(gx, gy, storage)

        def bil(img, xs, ys):
            xs = np.clip(xs, 0, w - 1); ys = np.clip(ys, 0, h - 1)
            x0 = np.floor(xs).astype(int); y0 = np.floor(ys).astype(int)
            x1 = np.minimum(x0 + 1, w - 1); y1 = np.minimum(y0 + 1, h - 1)
            fx = xs - x0; fy = ys - y0
            top = img[:, y0, x0] * (1 - fx) + img[:, y0, x1] * fx
            bot = img[:, y1, x0] * (1 - fx) + img[:, y1, x1] * fx
            return top * (1 - fy) + bot * fy

        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        wa = bil(ga, xx - half[0], yy - half[1])
        wb = bil(gb, xx + half[0], yy + half[1])
        ix, iy = wa[1] + wb[1], wa[2] + wb[2]
        e = wb[0] - wa[0]
        wt = np.maximum(1 / (1 + (e / 0.03) ** 2), 0.2)
        terms = np.stack([ix * ix, ix * iy, iy * iy, ix * e, iy * e, np.ones_like(e)]) * wt
        sums = box_2d_no_pad(terms, 2) * 1.0  # mean over valid points; ratio cancels the count
        xx_, xy, yy_, ex, ey = sums[:5] / np.maximum(sums[5], 1e-6)
        xx_ += 0.00008; yy_ += 0.00008
        det = np.maximum(xx_ * yy_ - xy * xy, 1e-8)
        dx = np.clip((yy_ * ex - xy * ey) / det, -0.65, 0.65)
        dy = np.clip((xx_ * ey - xy * ex) / det, -0.65, 0.65)
        ref = np.stack([half[0] - dx, half[1] - dy])
        np.testing.assert_allclose(storage["half1"][:, :48, :64], ref[:, :48, :64], atol=2e-4)

if __name__ == "__main__":
    unittest.main()
