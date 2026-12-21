#!/usr/bin/env python3
# /// script
# dependencies = ["numpy>=1.26", "pillow>=10"]
# ///
"""glb_preview.py — 无 GPU 的 GLB 平涂光栅预览（自渲染闭环用）。

用途: 把 .glb 用纯 CPU 光栅化成平涂着色 PNG（按材质基色 + 双方向光），供 AI 在
      无 Blender/无 GPU 环境下自检轮廓、比例与接触；不能替代 Blender 渲染验收。
依赖: numpy、pillow（PEP 723，uv run 自动隔离安装）。
用法:
  uv run glb_preview.py --glb model.glb --out front.png --yaw 6 --pitch 6
  uv run glb_preview.py --glb model.glb --out turn --turntable 4          # 前/右/后/左四张
  uv run glb_preview.py --glb model.glb --out face.png --yaw -19 --pitch 1 --center "[3.3,207,6]" --span 88
输出: PNG 文件；stdout JSON {"status":"ok","data":{"images":[...]}}；退出码 0=完成 1=解析失败 2=参数错误。
约定: Y 朝上；yaw/pitch 为度；--center 与 --span（毫米）可选，缺省自动取景到画幅 87%。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from glb_qa import parse_glb, read_accessor  # noqa: E402  复用同一解析器，避免两套口径


def load_scene(path: Path):
    g, bin_ = parse_glb(path)
    seen: set[int] = set()
    tris: list[tuple[np.ndarray, np.ndarray]] = []

    def walk(i: int, parent: np.ndarray) -> None:
        if i in seen:
            return
        seen.add(i)
        nd = g["nodes"][i]
        if "matrix" in nd and any(k in nd for k in ("translation", "rotation", "scale")):
            raise ValueError(f"node {i} mixes matrix and TRS")
        if "matrix" in nd:
            local = np.asarray(nd["matrix"], float)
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
                            [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-z*w)],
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
            raw = read_accessor(g, bin_, p["attributes"]["POSITION"]).astype(float)
            v = raw @ world[:3, :3].T + world[:3, 3]
            f = read_accessor(g, bin_, p["indices"]).astype(np.int64).reshape(-1, 3)
            m = p.get("material", 0)
            col = np.asarray(g["materials"][m].get("pbrMetallicRoughness", {})
                             .get("baseColorFactor", [1.0, 1.0, 1.0, 1.0]), float)[:3]
            tris.append((v, (f, col)))

    for i in g["scenes"][g.get("scene", 0)]["nodes"]:
        walk(i, np.eye(4))
    if not tris:
        raise ValueError("场景中没有网格")
    off = 0
    vs, fs, cs = [], [], []
    for v, (f, col) in tris:
        vs.append(v)
        fs.append(f + off)
        cs.append(np.tile(col, (len(v), 1)))
        off += len(v)
    return np.vstack(vs), np.vstack(fs), np.vstack(cs)


def render(V, F, C, yaw: float, pitch: float, w: int, h: int,
           center=None, span=None) -> Image.Image:
    a, b = np.radians([yaw, pitch])
    z = np.array([np.sin(a) * np.cos(b), np.sin(b), np.cos(a) * np.cos(b)])
    x = np.cross([0.0, 1.0, 0.0], z)
    x /= np.linalg.norm(x)
    M = np.stack([x, np.cross(x, z), z], 1)
    ctr = np.asarray(center, float) if center is not None else (V.min(0) + V.max(0)) / 2
    rel = (V - ctr) @ M
    if span is None:
        span = float(max(np.ptp(rel[:, 0]), np.ptp(rel[:, 1]))) / 0.87 or 1.0
    P = rel * (h / span)
    P[:, 0] += w / 2
    P[:, 1] += h / 2
    tri = P[F]
    nrm = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    nrm /= np.maximum(1e-12, np.linalg.norm(nrm, axis=1, keepdims=True))
    light = 0.41 + 0.65 * np.clip(nrm @ np.array([-0.5, -0.72, 0.67]), 0, 1) \
        + 0.21 * np.clip(nrm @ np.array([1.0, -0.33, 0.25]), 0, 1)
    face = np.clip((C[F[:, 0]] * light[:, None]) ** (1 / 2.2) * 255, 0, 255).astype(np.uint8)
    color = np.zeros_like(C, dtype=np.uint8)
    for k in range(3):
        color[F[:, k]] = face  # 平涂：同一面三顶点同色
    depth = np.full(w * h, -1e6)
    img = np.full(w * h, 3, dtype=np.uint8)  # 3=浅灰背景索引，稍后展开
    bg = np.array([224, 234, 239], dtype=np.uint8)
    order = np.argsort(-tri[:, :, 2].mean(1))  # 远的先画，近的后画覆盖
    for i in order:
        p = tri[i]
        lo = np.maximum(np.ceil(p.min(0)[:2]).astype(int), 0)
        hi = np.minimum([w, h], np.floor(p.max(0)[:2]).astype(int) + 1)
        if (hi <= lo).any():
            continue
        xs, ys = np.meshgrid(np.arange(lo[0], hi[0]), np.arange(lo[1], hi[1]))
        ax, ay = p[0, 0], p[0, 1]
        lx, ly = p[1, 0] - ax, p[1, 1] - ay
        qx, qy = p[2, 0] - ax, p[2, 1] - ay
        det = lx * qy - ly * qx
        if abs(det) < 1e-10:
            continue
        px = xs - ax
        py = ys - ay
        s = (px * qy - py * qx) / det
        t = (py * lx - px * ly) / det
        inside = (s >= 0) & (t >= 0) & (s + t <= 1)
        if not inside.any():
            continue
        ix = (ys * w + xs)[inside]
        zz = (p[0, 2] + s * (p[1, 2] - p[0, 2]) + t * (p[2, 2] - p[0, 2]))[inside]
        vis = zz > depth[ix]
        ix = ix[vis]
        depth[ix] = zz[vis]
        s2 = s[inside][vis][:, None]
        t2 = t[inside][vis][:, None]
        f0, f1, f2 = F[i]
        img[ix] = 1
        pix = (color[f0] * (1 - s2 - t2) + color[f1] * s2 + color[f2] * t2).astype(np.uint8)
        img[ix] = 1  # 标记为前景
        fg[ix] = pix
    out = np.where((img == 1)[:, None], fg, bg)
    return Image.fromarray(out.reshape(h, w, 3))


def main() -> int:
    ap = argparse.ArgumentParser(description="GLB 无 GPU 平涂光栅预览")
    ap.add_argument("--glb", required=True)
    ap.add_argument("--out", required=True, help="PNG 路径；--turntable 时作为前缀")
    ap.add_argument("--yaw", type=float, default=6.0)
    ap.add_argument("--pitch", type=float, default=6.0)
    ap.add_argument("--size", default="900x1000", help="宽x高，如 900x1000")
    ap.add_argument("--center", help="取景中心 [x,y,z]（毫米），缺省自动")
    ap.add_argument("--span", type=float, help="取景跨度（毫米），缺省自动 87%%")
    ap.add_argument("--turntable", type=int, default=0, help="N>0 时按 yaw 0/360N… 生成 N 张")
    args = ap.parse_args()
    try:
        w, h = (int(v) for v in args.size.lower().split("x"))
        center = json.loads(args.center) if args.center else None
    except ValueError as exc:
        print(json.dumps({"status": "error", "error": {"message": f"参数格式错误：{exc}",
                                                       "hint": "--size 用 宽x高；--center 用 JSON 数组"}}))
        return 2
    src = Path(args.glb)
    if not src.is_file():
        print(json.dumps({"status": "error", "error": {"message": f"文件不存在：{src}",
                                                       "hint": "检查 --glb 路径"}}))
        return 2
    try:
        V, F, C = load_scene(src)
    except (ValueError, KeyError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "error", "error": {"message": f"GLB 解析失败：{exc}",
                                                       "hint": "确认文件由本技能导出器生成"}}))
        return 1
    global fg
    fg = np.zeros((w * h, 3), dtype=np.uint8)
    shots = []
    yaws = [360.0 * i / args.turntable for i in range(args.turntable)] if args.turntable > 0 else [args.yaw]
    out = Path(args.out)
    for i, yw in enumerate(yaws):
        im = render(V, F, C, yw, args.pitch, w, h, center, args.span)
        path = out if args.turntable <= 0 else out.parent / f"{out.name}-{i:02d}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        im.save(path)
        shots.append(str(path.absolute()))
    print(json.dumps({"status": "ok", "data": {"images": shots, "count": len(shots)}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
