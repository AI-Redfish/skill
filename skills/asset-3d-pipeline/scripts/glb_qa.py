#!/usr/bin/env python3
# /// script
# dependencies = ["numpy>=1.26"]
# ///
"""glb_qa.py — GLB 2.0 数值回读：封闭性、包围盒、部件间隙、节点平移修正。

用途: 交付前验证本技能导出的 .glb。逐部件三角数/封闭体积/翻转面/包围盒（毫米），
      指定部件对的最小间隙与接触带（±1mm）带符号距离；可平移部件另存新文件后重验。
      只读输入文件；仅 --out 指定时写新文件，不覆盖输入。
dependencies: numpy（PEP 723，uv run 自动隔离安装）。
用法:
  uv run glb_qa.py --glb model.glb
  uv run glb_qa.py --glb model.glb --pair "Brim | digit 1:Sculta | brim"
  uv run glb_qa.py --glb model.glb --translate "Brim | thumb=0,0.02,0" --out fixed.glb --pair "Brim | thumb:Sculta | brim"
输出: stdout 纯 ASCII JSON {"status": "...", "data": {...}}，日志到 stderr；建议以 PYTHONUTF8=1 运行。
退出码: 0=完成；1=GLB 结构/解析错误；2=参数错误。
约定: 节点按 glTF 列主序 matrix 或 TRS 递归组合；bbox_mm/size_mm 使用 GLB 原始轴顺序（X,Y,Z），单位 mm；
      同时报 Blender Z-up 尺寸映射（X,Z,Y）；封闭性在焊接重合顶点（1e-5mm）后按边界边计数。
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

import numpy as np

_DT = {5120: "i1", 5121: "u1", 5122: "i2", 5123: "u2", 5124: "i4", 5125: "u4", 5126: "f4"}
_NC = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


def log(*a: object) -> None:
    print(*a, file=sys.stderr)


def parse_glb(path: Path) -> tuple[dict, bytes]:
    b = path.read_bytes()
    if len(b) < 20 or b[:4] != b"glTF":
        raise ValueError("缺少 glTF magic，不是 GLB 文件")
    version, total = struct.unpack_from("<II", b, 4)
    jlen, jtag = struct.unpack_from("<I4s", b, 12)
    if version != 2 or jtag != b"JSON":
        raise ValueError("不是 GLB 2.0 JSON 结构")
    g = json.loads(b[20:20 + jlen])
    off = 20 + jlen
    if off + 8 > len(b):
        raise ValueError("缺少 BIN chunk 头")
    blen, btag = struct.unpack_from("<I4s", b, off)
    off += 8
    if btag != b"BIN\x00":
        raise ValueError("缺少 BIN chunk")
    bin_ = b[off:off + blen]
    if len(bin_) < blen:
        raise ValueError("BIN chunk 被截断")
    return g, bin_


def read_accessor(g: dict, bin_: bytes, idx: int) -> np.ndarray:
    a = g["accessors"][idx]
    v = g["bufferViews"][a["bufferView"]]
    t = np.dtype(_DT[a["componentType"]])
    n = _NC[a["type"]]
    start = v.get("byteOffset", 0) + a.get("byteOffset", 0)
    if a.get("byteStride"):
        arr = np.ndarray((a["count"], n), t, bin_, start, strides=(a["byteStride"], t.itemsize)).copy()
    else:
        if start + a["count"] * n * t.itemsize > len(bin_):
            raise ValueError(f"accessor {idx} 越界")
        arr = np.frombuffer(bin_, t, a["count"] * n, start).reshape(a["count"], n)
    return arr


def world_parts(g: dict, bin_: bytes) -> dict[str, tuple[np.ndarray, np.ndarray, np.ndarray | None]]:
    seen: set[int] = set()
    parts: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray | None]] = {}

    def walk(i: int, parent: np.ndarray) -> None:
        if i in seen:
            raise ValueError(f"节点 {i} 被多个父级引用")
        seen.add(i)
        nd = g["nodes"][i]
        if "matrix" in nd and any(k in nd for k in ("translation", "rotation", "scale")):
            raise ValueError(f"node {i} mixes matrix and TRS")
        if "matrix" in nd:
            local = np.asarray(nd["matrix"], dtype=float)
            if local.size != 16 or not np.isfinite(local).all():
                raise ValueError(f"node {i} matrix must contain 16 finite values")
            local = local.reshape((4, 4), order="F")
        else:
            tr = np.asarray(nd.get("translation", [0.0, 0.0, 0.0]), float)
            sc = np.asarray(nd.get("scale", [1.0, 1.0, 1.0]), float)
            q = np.asarray(nd.get("rotation", [0.0, 0.0, 0.0, 1.0]), float)
            if tr.shape != (3,) or sc.shape != (3,) or q.shape != (4,) or not np.isfinite(np.r_[tr, sc, q]).all():
                raise ValueError(f"node {i} has invalid TRS")
            qlen = np.linalg.norm(q)
            if qlen < 1e-12:
                raise ValueError(f"node {i} has zero quaternion")
            x, y, z, w = q / qlen
            rot = np.array([[1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
                            [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
                            [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]])
            local = np.eye(4)
            local[:3, :3] = rot @ np.diag(sc)
            local[:3, 3] = tr
        world = parent @ local
        for c in nd.get("children", []):
            walk(c, world)
        if "mesh" not in nd:
            return
        for p in g["meshes"][nd["mesh"]]["primitives"]:
            if "indices" not in p or "POSITION" not in p.get("attributes", {}):
                raise ValueError(f"mesh {nd['mesh']} 缺 indices/POSITION")
            raw = read_accessor(g, bin_, p["attributes"]["POSITION"]).astype(float)
            v = raw @ world[:3, :3].T + world[:3, 3]
            f = read_accessor(g, bin_, p["indices"]).astype(np.int64).reshape(-1, 3)
            nrm = None
            if "NORMAL" in p.get("attributes", {}):
                nrm = read_accessor(g, bin_, p["attributes"]["NORMAL"]).astype(float)
                nrm = nrm @ np.linalg.inv(world[:3, :3])
                nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
            name = nd["name"]
            if name in parts:
                name = f"{name}#{len(parts)}"
            parts[name] = (v * 1000.0, f, nrm)  # 米 → 毫米

    for i in g["scenes"][g.get("scene", 0)]["nodes"]:
        walk(i, np.eye(4))
    if not parts:
        raise ValueError("场景中没有网格部件")
    return parts


def part_metrics(name: str, v: np.ndarray, f: np.ndarray, nrm: np.ndarray | None) -> dict:
    tri = v[f]
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    cross = np.cross(b - a, c - a)
    volume = float((a * cross).sum() / 6.0)
    inverted = 0
    if nrm is not None and len(nrm) == len(v):
        face_n = nrm[f].mean(axis=1)
        inverted = int((np.einsum("ij,ij->i", face_n, cross) < 0).sum())
    edges = np.unique(np.round(v, 5), axis=0, return_inverse=True)[1][f]
    edges = np.sort(edges[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1)
    uniq, counts = np.unique(edges, axis=0, return_counts=True)
    boundary = int((counts == 1).sum())
    return {"name": name, "tris": int(len(f)), "verts": int(len(v)),
            "closed": bool(boundary == 0), "boundary_edges": boundary,
            "closed_note": "焊接重合顶点（1e-5mm）后按边界边计数，极点未焊重合点不误报",
            "volume_mm3": round(volume, 3), "inverted_faces": inverted,
            "bbox_mm": [v.min(0).round(3).tolist(), v.max(0).round(3).tolist()]}


def point_tri_stats(pts: np.ndarray, tri: np.ndarray, band: float = 1.0, block: int = 512):
    """点集到三角面片集。返回 (最小绝对距离，接触带内最小带符号距离或 None)。
    带符号距离仅统计投影落点在面内且 |d|≤band 的接触带候选（负=点在面法向背侧，
    即微穿插）；远离接触带的背面投影不参与，避免相邻部件的远端面干扰判定。"""
    a = tri[:, 0]
    e1 = tri[:, 1] - a
    e2 = tri[:, 2] - a
    nrm = np.cross(e1, e2)
    area = np.linalg.norm(nrm, axis=1)
    keep = area > 1e-9
    a, e1, e2, nrm, area = a[keep], e1[keep], e2[keep], nrm[keep], area[keep]
    dot11 = np.einsum("ij,ij->i", e1, e1)
    dot12 = np.einsum("ij,ij->i", e1, e2)
    dot22 = np.einsum("ij,ij->i", e2, e2)
    det = dot11 * dot22 - dot12 * dot12
    ok = det > 1e-9
    a, e1, e2, nrm, area = a[ok], e1[ok], e2[ok], nrm[ok], area[ok]
    dot11, dot12, dot22, det = dot11[ok], dot12[ok], dot22[ok], det[ok]
    best_abs, best_signed = np.inf, np.inf
    for s in range(0, len(a), block):
        sl = slice(s, s + block)
        A, E1, E2, N, D = a[sl], e1[sl], e2[sl], nrm[sl], det[sl]
        if not len(A):
            continue
        w = pts[:, None, :] - A[None, :, :]
        w1 = np.einsum("mkj,kj->mk", w, E1)
        w2 = np.einsum("mkj,kj->mk", w, E2)
        with np.errstate(divide="ignore", invalid="ignore"):
            u = (w1 * dot22[sl][None, :] - w2 * dot12[sl][None, :]) / D[None, :]
            vv = (w2 * dot11[sl][None, :] - w1 * dot12[sl][None, :]) / D[None, :]
        inside = (u >= -1e-9) & (vv >= -1e-9) & (u + vv <= 1 + 1e-9)
        if not inside.any():
            continue
        d = np.einsum("mkj,kj->mk", w, N) / area[sl][None, :]
        cand = np.abs(d)[inside]
        best_abs = min(best_abs, float(cand.min()))
        near = d[inside & (np.abs(d) <= band)]
        if near.size:
            best_signed = min(best_signed, float(near.min()))
    return best_abs, (None if best_signed is np.inf else best_signed)


def seg_seg_min_dist(P1: np.ndarray, Q1: np.ndarray, P2: np.ndarray, Q2: np.ndarray, block: int = 128) -> float:
    """两组线段两两最小距离（Ericson clamped 段-段距离，向量化分块）。"""
    d1 = Q1 - P1
    d2 = Q2 - P2
    a = np.einsum("ij,ij->i", d1, d1)
    e = np.einsum("ij,ij->i", d2, d2)
    a_s = np.where(a < 1e-12, 1.0, a)
    e_s = np.where(e < 1e-12, 1.0, e)
    best = np.inf
    for s in range(0, len(P1), block):
        p1 = P1[s:s + block, None, :]                # (nb,1,3)
        d1b = d1[s:s + block]                        # (nb,3)
        r = p1 - P2[None, :, :]                      # (nb,m2,3)
        av = a[s:s + block, None]                    # (nb,1)
        avs = a_s[s:s + block, None]
        bv = d1b @ d2.T                              # (nb,m2)
        cv = (d1b[:, None, :] * r).sum(-1)           # (nb,m2)
        ev = e[None, :]                              # (1,m2)
        es = e_s[None, :]
        fv = (d2[None, :, :] * r).sum(-1)            # (nb,m2)
        denom = av * ev - bv * bv
        safe = np.where(np.abs(denom) < 1e-14, np.nan, denom)
        with np.errstate(divide="ignore", invalid="ignore"):
            sc = np.nan_to_num(np.clip((bv * fv - cv * ev) / safe, 0.0, 1.0), nan=0.0)
        tc = np.clip((bv * sc + fv) / es, 0.0, 1.0)
        sc = np.clip((bv * tc - cv) / avs, 0.0, 1.0)
        diff = sc[:, :, None] * d1b[:, None, :] - tc[:, :, None] * d2[None, :, :] + r
        best = min(best, float(np.sqrt((diff * diff).sum(-1)).min()))
    return best


def pair_gap(pa: tuple, pb: tuple) -> dict:
    va, fa, _ = pa
    vb, fb, _ = pb
    ta, tb = va[fa], vb[fb]
    g1, s1 = point_tri_stats(va, tb)
    g2, s2 = point_tri_stats(vb, ta)
    gap = min(g1, g2)
    signed_vals = [x for x in (s1, s2) if x is not None]
    signed = min(signed_vals) if signed_vals else None
    ea = np.unique(np.sort(fa[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1), axis=0)
    eb = np.unique(np.sort(fb[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1), axis=0)
    note = ""
    if len(ea) * len(eb) <= 50_000_000:
        gap = min(gap, seg_seg_min_dist(va[ea[:, 0]], va[ea[:, 1]], vb[eb[:, 0]], vb[eb[:, 1]]))
    else:
        note = "边-边检验因规模跳过"
    return {"gap_mm": round(float(gap), 6),
            "signed_min_mm": round(signed, 6) if signed is not None else None,
            "note": (note + "；" if note else "") + "signed 为 ±1mm 接触带内最小带符号距离，负值=存在投影落于背面的点，可能为微穿插或背面投影，需结合视觉验收解读"}


def apply_translations(g: dict, edits: list[str]) -> dict[str, int]:
    applied: dict[str, int] = {}
    for item in edits:
        name, _, vec = item.partition("=")
        parts_ = [float(x) for x in vec.split(",")]
        if len(parts_) != 3:
            raise ValueError(f"平移格式应为 名称=dx,dy,dz（毫米）：{item}")
        delta = np.asarray(parts_) / 1000.0
        hit = 0
        for nd in g["nodes"]:
            if nd.get("name") == name:
                t = np.asarray(nd.get("translation", [0.0, 0.0, 0.0]), float) + delta
                nd["translation"] = t.round(9).tolist()
                hit += 1
        if not hit:
            raise ValueError(f"未找到名为 {name!r} 的节点")
        applied[name] = hit
    return applied


def save_glb(g: dict, bin_: bytes, path: Path) -> None:
    j = json.dumps(g, separators=(",", ":"), allow_nan=False).encode("utf-8")
    j += b" " * ((-len(j)) % 4)
    b2 = bin_ + b"\0" * ((-len(bin_)) % 4)
    total = 20 + len(j) + 8 + len(b2)
    path.write_bytes(struct.pack("<4sII", b"glTF", 2, total)
                     + struct.pack("<I4s", len(j), b"JSON") + j
                     + struct.pack("<I4s", len(b2), b"BIN\x00") + b2)


def main() -> int:
    ap = argparse.ArgumentParser(description="GLB 数值回读：封闭性、包围盒、部件间隙、平移修正")
    ap.add_argument("--glb", required=True, help="输入 .glb 路径")
    ap.add_argument("--pair", action="append", default=[], help="部件对 名称A:名称B，可重复")
    ap.add_argument("--translate", action="append", default=[], help="名称=dx,dy,dz（毫米），可重复")
    ap.add_argument("--out", help="平移修正后另存的新 .glb 路径（不覆盖输入）")
    args = ap.parse_args()
    src = Path(args.glb)
    if not src.is_file():
        print(json.dumps({"status": "error", "error": {"message": f"文件不存在：{src}",
                                                       "hint": "检查 --glb 路径"}}))
        return 2
    try:
        g, bin_ = parse_glb(src)
        if args.translate:
            apply_translations(g, args.translate)
        parts = world_parts(g, bin_)
    except (ValueError, KeyError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "error", "error": {"message": f"GLB 解析失败：{exc}",
                                                       "hint": "确认文件由本技能导出器生成"}}))
        return 1
    if args.out:
        out = Path(args.out)
        if out.resolve() == src.resolve():
            print(json.dumps({"status": "error", "error": {"message": "--out 不能与输入相同",
                                                           "hint": "换一个新文件名"}}))
            return 2
        save_glb(g, bin_, out)
        log(f"已写出修正副本 {out}")
    metrics = {k: part_metrics(k, *v) for k, v in parts.items()}
    pairs = []
    for item in args.pair:
        name_a, sep, name_b = item.partition(":")
        if not sep or name_a not in parts or name_b not in parts:
            known = "、".join(list(parts)[:40]) + ("…" if len(parts) > 40 else "")
            print(json.dumps({"status": "error", "error": {"message": f"部件对无效：{item!r}",
                                                           "hint": f"可用部件名：{known}"}}))
            return 2
        entry = {"a": name_a, "b": name_b, **pair_gap(parts[name_a], parts[name_b])}
        pairs.append(entry)
        log(f"pair {name_a} ↔ {name_b}: gap={entry['gap_mm']}mm signed={entry['signed_min_mm']}mm")
    allv = np.vstack([v for v, _, _ in parts.values()])
    size_xyz = allv.max(0) - allv.min(0)
    size = size_xyz.round(3).tolist()
    blender_z_up = size_xyz[[0, 2, 1]].round(3).tolist()
    print(json.dumps({"status": "ok",
                      "data": {"parts": list(metrics.values()), "pairs": pairs,
                               "size_mm": size, "size_mm_glb_xyz": size,
                               "size_mm_blender_xyz": blender_z_up,
                               "part_count": len(parts),
                               "out": str(Path(args.out).absolute()) if args.out else None}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
