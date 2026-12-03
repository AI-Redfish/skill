#!/usr/bin/env python3
"""summarize_clip.py — 小红书条目多模态总结：输入准备与 summary.md 写入（Agent 协作，纯标准库）。

分工：脚本做可机械化的部分（解析 note.md、探测媒体、视频抽帧、校验 coverage、
写 summary.md、校验原件哈希）；宿主 Agent 用自身多模态能力读取图片与视频帧并撰写正文。
脚本不调用任何云端模型或 API，不读取凭据，不改写原件。

用法：
  uv run scripts/summarize_clip.py prepare --dir <条目目录> [--interval 2] [--max-frames 30] [--min-frames 6] [--frame-width 720] [--work <临时目录>]
  uv run scripts/summarize_clip.py write --dir <条目目录> --body <正文.md|->
                                       [--read text,images,video_frames]
                                       [--unread "audio：未转写（原因）"]...
                                       [--transcript <转写txt>] [--work <临时目录>] [--no-clean] [--force]
  uv run scripts/summarize_clip.py verify --dir <条目目录>
  uv run scripts/summarize_clip.py clean --work <临时目录>

流程：prepare → Agent 读取 to_read 中的图片/视频保留帧并撰写正文 → write → verify。
抽帧策略：主视频按固定间隔采样（候选点 t=k*interval），一次解码出 32×32 灰度缩略图做条带差分去重，
只对保留帧逐个 seek 抽 JPEG；静止段落只留一帧，字幕/画面变化处必留帧。
抽帧与草稿放系统临时目录（work_dir），write 默认清理；条目目录只新增 summary.md。

输出：JSON 到 stdout，日志到 stderr。退出码：0 成功；2 失败。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as c  # noqa: E402

VERSION = "0.3.1"
DEFAULT_INTERVAL_SEC = 2.0      # 采样间隔（秒）：候选点 t_k = k * interval
DEFAULT_MAX_FRAMES = 30        # 候选帧上限：超过则放大间隔
DEFAULT_MIN_FRAMES = 6         # 候选帧下限：不足则缩小间隔（去重后保留帧可少于该值）
MAX_FRAMES_LIMIT = 60          # --max-frames / --frames 的硬上限
THUMB_SIZE = 32                # 缩略图边长（像素），一次解码 scale=32:32 灰度
THUMB_BYTES = THUMB_SIZE * THUMB_SIZE
THUMB_BANDS = 8                # 横向条带数，带 0 在顶部
BAND_DIFF_THRESHOLD = 12.0     # 条带平均绝对差阈值（0–255 灰度）；任一条带 > 阈值即保留该帧。
                               # 测试条目实测（32×32 灰度、相邻候选）：静止噪声 ≤ 6，仅字幕变化 12–22（集中在带 4–6），切镜 ≥ 25
THUMB_TIMEOUT_PER_SEC = 4      # 缩略图整段解码超时 = max(PROBE_TIMEOUT_SEC, duration * 4)
PROBE_TIMEOUT_SEC = 60
DEFAULT_FRAME_WIDTH = 720
IMAGE_RE = re.compile(r"^img-(\d+)\.(jpe?g|png|webp|gif|avif)$", re.I)
LIVE_RE = re.compile(r"^img-(\d+)-live\.mp4$", re.I)
VIDEO_NAMES = ("video.mp4", "video.m4s")
DIMENSIONS = ("text", "images", "video_frames", "audio")


class SummaryError(Exception):
    """带 code/message/hint 的业务错误，由 main() 统一转 JSON。"""

    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


# ---------- 解析 ----------

def parse_front_matter(text: str) -> dict:
    """解析 note.md / summary.md 的 front matter：JSON 标量、数组、一级嵌套映射。"""
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 4)
    if end < 0:
        return {}
    fm: dict = {}
    current: str | None = None
    for line in text[4:end].split("\n"):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indented = line != line.lstrip()
        if not indented:
            current = None
        key, sep, raw = stripped.partition(":")
        if not sep:
            continue
        key, raw = key.strip(), raw.strip()
        if raw == "":
            current = key
            fm[current] = {}
            continue
        try:
            val = json.loads(raw)
        except json.JSONDecodeError:
            val = raw
        if indented and current is not None:
            fm[current][key] = val
        else:
            fm[key] = val
    return fm


def parse_coverage(read: list[str] | None, unread: list[str] | None) -> dict:
    """read=['text','images'] unread=['audio：未转写（原因）'] → {dim: 'read' | 'unread:<原因>'}。"""
    cov: dict = {}
    for dim in read or []:
        dim = dim.strip()
        if not dim:
            continue
        if dim not in DIMENSIONS:
            raise SummaryError("coverage-bad-dim", f"未知维度: {dim}", "可选 " + "/".join(DIMENSIONS))
        cov[dim] = "read"
    for item in unread or []:
        item = item.strip()
        if not item:
            continue
        m = re.match(r"^(text|images|video_frames|audio)\s*[:：]\s*(.+)$", item)
        if not m:
            raise SummaryError("coverage-bad-unread", f"unread 需为「维度：原因」: {item}",
                               "例：audio：未转写（本机无转写工具）")
        cov[m.group(1)] = f"unread:{m.group(2).strip()}"
    return cov


def validate_coverage(cov: dict, required: list[str]) -> None:
    """每个必需维度必须声明 read 或 unread，逼出显式标注。"""
    missing = [d for d in required if d not in cov]
    if missing:
        raise SummaryError("coverage-incomplete", "未标注维度: " + ", ".join(missing),
                           "用 --read 声明已读，或用 --unread「维度：原因」声明未读")


# ---------- 哈希与工具 ----------

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def ffmpeg_version(ffmpeg: str | None) -> str:
    if not ffmpeg:
        return "无 ffmpeg（未探测/未抽帧）"
    try:
        proc = subprocess.run([ffmpeg, "-version"], capture_output=True, encoding="utf-8",
                              errors="replace", timeout=15)
        m = re.search(r"ffmpeg version (\S+)", proc.stdout or "")
        return f"ffmpeg {m.group(1)}" if m else "ffmpeg（版本未知）"
    except (OSError, subprocess.TimeoutExpired):
        return "ffmpeg（版本未知）"


def _run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONUTF8": "1"}
    return subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace",
                          timeout=timeout, env=env)


def _run_bytes(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    """二进制版 _run：stdout 保持 bytes（rawvideo 缩略图）。"""
    return subprocess.run(cmd, capture_output=True, timeout=timeout)


def mmss(t: float) -> str:
    return f"{int(t // 60):02d}:{int(t % 60):02d}"


# ---------- 采样与抽帧 ----------

def plan_sampling(duration: float, interval: float | None = None, max_frames: int = DEFAULT_MAX_FRAMES,
                  min_frames: int = DEFAULT_MIN_FRAMES) -> tuple[float, int]:
    """换算采样间隔与候选数。候选点 t_k = k*interval（k≥0，t_k < duration），候选数 = ceil(duration/interval)；
    候选数 > max_frames → interval = duration/max_frames；< min_frames → interval = duration/min_frames。"""
    max_frames = max(1, min(int(max_frames), MAX_FRAMES_LIMIT))
    min_frames = max(1, min(int(min_frames), max_frames))
    interval = DEFAULT_INTERVAL_SEC if interval is None else float(interval)
    if not math.isfinite(interval) or interval <= 0:
        raise SummaryError("sampling-bad-interval", f"采样间隔必须为正数: {interval}",
                           "--interval 传 0.1–60 之间的秒数")
    if duration <= 0:
        return interval, 0
    n = max(1, math.ceil(duration / interval - 1e-9))
    if n > max_frames:
        interval, n = duration / max_frames, max_frames
    elif n < min_frames:
        interval, n = duration / min_frames, min_frames
    return interval, n


def decode_thumbnails(ffmpeg: str, path: Path, interval: float, duration: float) -> list[bytes]:
    """一次解码输出 32×32 灰度缩略图序列。fps=1/interval:round=up 使第 k 张恰为 t=k*interval 时刻显示的帧
    （与 -ss k*interval 抽帧一致；默认 round=near 会晚半个间隔）。失败返回空列表，只记日志。"""
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(path),
           "-vf", f"fps=1/{interval:.6f}:round=up,scale={THUMB_SIZE}:{THUMB_SIZE}",
           "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    timeout = max(PROBE_TIMEOUT_SEC, int(duration * THUMB_TIMEOUT_PER_SEC))
    try:
        proc = _run_bytes(cmd, timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        c.log(f"缩略图解码失败 {path.name}: {e}")
        return []
    data = proc.stdout or b""
    usable = len(data) - len(data) % THUMB_BYTES
    if usable < len(data):
        c.log(f"缩略图数据长度 {len(data)} 不是 {THUMB_BYTES} 的整数倍，忽略尾部")
    thumbs = [data[i:i + THUMB_BYTES] for i in range(0, usable, THUMB_BYTES)]
    if not thumbs:
        c.log(f"缩略图解码失败 {path.name}: {_error_summary((proc.stderr or b'').decode('utf-8', 'replace'))}")
    return thumbs


def band_diffs(prev: bytes, cur: bytes) -> list[float]:
    """逐横带计算平均绝对差（0–255 灰度），返回 THUMB_BANDS 个值；带 0 在顶部。"""
    px = THUMB_BYTES // THUMB_BANDS
    return [sum(abs(cur[i] - prev[i]) for i in range(b * px, (b + 1) * px)) / px
            for b in range(THUMB_BANDS)]


def select_kept(thumbs: list[bytes], threshold: float = BAND_DIFF_THRESHOLD) -> list[dict]:
    """条带差分去重：每帧与「上一保留帧」比较，任一条带平均绝对差 > threshold 即保留；首帧必保留。
    返回 [{index, changed_bands}]（index 为候选序号，首帧 changed_bands=[]）。"""
    kept: list[dict] = []
    ref: bytes | None = None
    for i, th in enumerate(thumbs):
        if len(th) != THUMB_BYTES:
            continue
        if ref is None:
            kept.append({"index": i, "changed_bands": []})
            ref = th
            continue
        changed = [b for b, d in enumerate(band_diffs(ref, th)) if d > threshold]
        if changed:
            kept.append({"index": i, "changed_bands": changed})
            ref = th
    return kept


def extract_frames(ffmpeg: str, path: Path, entries: list[dict], width: int, work_dir: Path, stem: str,
                   src_width: int | None = None) -> list[dict]:
    """按 entries[].t 逐个 seek 抽帧（-ss 在 -i 前快速定位），entries 其余字段原样带入结果；单帧失败只记日志。"""
    frames: list[dict] = []
    vf = []
    if src_width and src_width > width:
        vf = ["-vf", f"scale={width}:-2"]
    for i, entry in enumerate(entries, 1):
        t = float(entry["t"])
        out = work_dir / f"{stem}-f{i:02d}.jpg"
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(path),
               "-frames:v", "1", *vf, "-y", str(out)]
        try:
            proc = _run(cmd, PROBE_TIMEOUT_SEC)
        except (OSError, subprocess.TimeoutExpired) as e:
            c.log(f"抽帧失败 {out.name}: {e}")
            continue
        if proc.returncode == 0 and out.is_file() and out.stat().st_size > 0:
            extra = {k: v for k, v in entry.items() if k != "t"}
            frames.append({"file": str(out), "t_sec": round(t, 1), "t_label": mmss(t), "source": path.name, **extra})
        else:
            c.log(f"抽帧失败 {out.name}: {_error_summary(proc.stderr or '')}")
    return frames


def sample_video_frames(ffmpeg: str, path: Path, info: dict, width: int, work_dir: Path, stem: str,
                        interval: float | None = None, max_frames: int = DEFAULT_MAX_FRAMES,
                        min_frames: int = DEFAULT_MIN_FRAMES, frames: int | None = None
                        ) -> tuple[list[dict], dict, list[str]]:
    """主视频：按间隔采样 → 缩略图条带差分去重 → 保留帧逐个 seek 抽 JPEG。返回 (frames, sampling, degraded)。
    缩略图解码失败时不去重，按候选点全量抽取并记降级。"""
    duration = float(info["duration"])
    if frames is not None:  # 已废弃的 --frames：按帧数算间隔，候选数固定为帧数
        frames = max(1, min(int(frames), MAX_FRAMES_LIMIT))
        interval, max_frames, min_frames = duration / frames, frames, frames
        c.log(f"--frames 已废弃（等价 --interval {interval:.3f} --min-frames {frames} --max-frames {frames}），"
              "建议改用 --interval")
    interval, planned = plan_sampling(duration, interval, max_frames, min_frames)
    degraded: list[str] = []
    thumbs = decode_thumbnails(ffmpeg, path, interval, duration)
    if thumbs:
        kept = select_kept(thumbs)
    else:
        kept = [{"index": k, "changed_bands": []} for k in range(planned) if k * interval < duration]
        degraded.append(f"{path.name}：缩略图解码失败 → 未去重，按间隔 {interval:.1f}s 抽取 {len(kept)} 个候选点")
    entries = [{"t": k["index"] * interval, "changed_bands": k["changed_bands"]}
               for k in kept if k["index"] * interval < duration]
    out = extract_frames(ffmpeg, path, entries, width, work_dir, stem, info["width"])
    sampling = {"interval": round(interval, 3), "max_frames": max_frames, "kept": len(out),
                "candidates": len(thumbs) or planned}
    c.log(f"采样：间隔 {interval:.2f}s，候选 {sampling['candidates']}，去重保留 {len(entries)}，抽出 {len(out)}")
    return out, sampling, degraded


# ---------- 探测 ----------

_ERR_KEYWORDS = ("atom not found", "invalid", "error", "could not", "unable", "failed",
                "corrupt", "not found", "no such", "cannot", "unable to")


def _error_summary(stderr: str) -> str:
    """取最能说明原因的一行：优先含错误关键词的行，否则第一条非结构性输出。"""
    skip = ("Input #", "Output #", "Stream mapping", "At least one output")
    lines = [s for s in (line.strip() for line in stderr.splitlines())
             if s and not s.startswith(skip) and not s.startswith("Metadata")]
    if not lines:
        return "未知错误"
    for s in lines:
        low = s.lower()
        if any(k in low for k in _ERR_KEYWORDS) and "low score" not in low:
            return s[:200]
    return lines[0][:200]


def probe_media(ffmpeg: str | None, path: Path, kind: str | None = None) -> dict:
    """用 `ffmpeg -i` 的 stderr 解析时长/分辨率/编解码/音轨；无 ffprobe 依赖。失败不抛异常。"""
    if kind is None:
        kind = "video" if path.suffix.lower() in (".mp4", ".m4s", ".mov", ".webm", ".mkv") else "image"
    info = {"file": path.name, "kind": kind, "size": path.stat().st_size, "probe_ok": False,
            "error": None, "duration": None, "width": None, "height": None, "fps": None,
            "video_codec": None, "audio_codec": None, "audio_track": None}
    if not ffmpeg:
        info["error"] = "ffmpeg 不在 PATH，无法探测与抽帧"
        return info
    try:
        proc = _run([ffmpeg, "-hide_banner", "-i", str(path)], PROBE_TIMEOUT_SEC)
    except (OSError, subprocess.TimeoutExpired) as e:
        info["error"] = f"ffmpeg 运行失败: {e}"
        return info
    out = (proc.stderr or "") + (proc.stdout or "")
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", out)
    if m:
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    vm = re.search(r"Stream #\d+:\d+.*?: Video:\s*([A-Za-z0-9_]+).*?,\s*(\d{2,5})x(\d{2,5})", out)
    if vm:
        info["video_codec"] = vm.group(1)
        info["width"], info["height"] = int(vm.group(2)), int(vm.group(3))
        if kind == "video":
            fm_ = re.search(r"([\d.]+) fps", out)
            info["fps"] = float(fm_.group(1)) if fm_ else None
    am = re.search(r"Stream #\d+:\d+.*?: Audio:\s*([A-Za-z0-9_]+)", out)
    if am:
        info["audio_codec"] = am.group(1)
        info["audio_track"] = True
    elif vm and kind == "video":
        info["audio_track"] = False
    if not vm:
        info["error"] = "未识别到视频/图片流: " + _error_summary(proc.stderr or "")
        return info
    if kind == "video" and info["duration"] is None:
        info["error"] = "无法读取时长: " + _error_summary(proc.stderr or "")
        return info
    info["probe_ok"] = True
    return info


def _scan_media(dir_path: Path, inv: dict, ffmpeg: str | None, width: int, work_dir: Path | None,
                interval: float | None = None, max_frames: int = DEFAULT_MAX_FRAMES,
                min_frames: int = DEFAULT_MIN_FRAMES, frames: int | None = None
                ) -> tuple[dict, list[dict], list[str], dict | None]:
    """探测全部媒体；work_dir 非空时抽帧（主视频按间隔采样+去重，实况视频取中间 1 帧）。
    返回 (media, extracted, degraded, sampling)；sampling 仅描述主视频，无主视频时为 None。"""
    media = {"images": [], "live": [], "video": None}
    extracted: list[dict] = []
    degraded: list[str] = []
    sampling: dict | None = None
    for name in inv["images"]:
        info = probe_media(ffmpeg, dir_path / name, "image")
        media["images"].append(info)
        if not info["probe_ok"]:
            degraded.append(f"{name}：{info['error']}（图片仍可直接读取，仅无尺寸信息）")
    for name in inv["live"]:
        info = probe_media(ffmpeg, dir_path / name, "video")
        media["live"].append(info)
        if info["probe_ok"] and work_dir:
            extracted += extract_frames(ffmpeg, dir_path / name,
                                        [{"t": info["duration"] / 2, "changed_bands": []}],
                                        width, work_dir, Path(name).stem, info["width"])
        elif not info["probe_ok"]:
            degraded.append(f"{name}：{info['error']} → 该实况视频画面未读取")
    if inv["video"]:
        info = probe_media(ffmpeg, dir_path / inv["video"], "video")
        media["video"] = info
        if info["probe_ok"] and work_dir:
            out, sampling, dg = sample_video_frames(ffmpeg, dir_path / inv["video"], info, width, work_dir,
                                                    "video", interval, max_frames, min_frames, frames)
            extracted += out
            degraded += dg
            if not out:
                degraded.append(f"{inv['video']}：抽帧全部失败 → 视频画面未读取")
        elif not info["probe_ok"]:
            degraded.append(f"{inv['video']}：{info['error']} → 视频画面与音频未读取")
    return media, extracted, degraded, sampling


# ---------- 清单与准备 ----------

def inventory(dir_path: Path) -> dict:
    """识别条目目录原件：note.md、img-NN.ext、img-NN-live.mp4、video.mp4|m4s。忽略其他文件。"""
    images, live = [], []
    for p in sorted(dir_path.iterdir()):
        m = IMAGE_RE.match(p.name)
        if m:
            images.append(p.name)
            continue
        m = LIVE_RE.match(p.name)
        if m:
            live.append(p.name)
    video = next((n for n in VIDEO_NAMES if (dir_path / n).is_file()), None)
    originals = ["note.md", *images, *live, *([video] if video else [])]
    return {"images": images, "live": live, "video": video, "originals": originals}


def _required_coverage(inv: dict, media: dict) -> list[str]:
    req = ["text"]
    if media["images"]:
        req.append("images")
    if media["video"] or media["live"]:
        req.append("video_frames")
    videos = ([media["video"]] if media["video"] else []) + list(media["live"])
    tracks = [v["audio_track"] for v in videos]
    if any(t is True for t in tracks) or (videos and any(t is None for t in tracks)):
        req.append("audio")
    return req


def _audio_summary(media: dict) -> dict:
    videos = ([media["video"]] if media["video"] else []) + list(media["live"])
    tracks = [v["audio_track"] for v in videos]
    if any(t is True for t in tracks):
        track = True
    elif tracks and all(t is False for t in tracks):
        track = False
    elif tracks:
        track = None
    else:
        track = False
    return {"track": track, "transcript": None,
            "hint": "音频未转写时用 --unread \"audio：原因\" 显式标注；有转写 txt 时 write --transcript 传入"}


def default_work_parent(workspace: str | Path | None = None) -> Path:
    """临时目录父目录（规则 11）：<运行时工作空间>/.agents/out/YYYYMMDD/auto-browser-redbook/tmp/。

    运行时工作空间默认取当前目录，与 redbook_clip.py 的 --out 默认根一致；不放系统 TEMP。"""
    base = Path(workspace).expanduser().absolute() if workspace else Path.cwd()
    parent = base / ".agents" / "out" / c.local_date_str() / "auto-browser-redbook" / "tmp"
    parent.mkdir(parents=True, exist_ok=True)
    return parent


def prepare(dir_path: Path, frames: int | None = None, frame_width: int = DEFAULT_FRAME_WIDTH,
            work_dir: str | Path | None = None, ffmpeg: str | None = None, interval: float | None = None,
            max_frames: int = DEFAULT_MAX_FRAMES, min_frames: int = DEFAULT_MIN_FRAMES) -> dict:
    """解析 note.md、记录原件哈希、探测媒体；主视频按间隔采样+条带差分去重后抽保留帧到临时目录，输出待读清单。
    frames（已废弃）等价于 interval = duration/frames 且候选数固定为 frames；与 interval 互斥。"""
    dir_path = Path(dir_path)
    note_path = dir_path / "note.md"
    if not note_path.is_file():
        raise SummaryError("note-missing", f"条目目录缺少 note.md: {dir_path}", "先运行 redbook_clip.py 沉淀笔记")
    if frames is not None and interval is not None:
        raise SummaryError("frames-interval-conflict", "--frames 与 --interval 不能同时使用",
                           "--frames 已废弃：二选一，建议只用 --interval")
    if ffmpeg is None:
        ffmpeg = find_ffmpeg()
    frame_width = max(160, min(int(frame_width), 1920))

    if work_dir:
        work = Path(work_dir)
        work.mkdir(parents=True, exist_ok=True)
    else:
        work = Path(tempfile.mkdtemp(prefix="redbook-summary-", dir=default_work_parent()))

    note_text = note_path.read_text(encoding="utf-8", errors="replace")
    fm = parse_front_matter(note_text)
    inv = inventory(dir_path)
    originals = {name: sha256_file(dir_path / name) for name in inv["originals"]}
    media, extracted, degraded, sampling = _scan_media(dir_path, inv, ffmpeg, frame_width, work,
                                                        interval, max_frames, min_frames, frames)
    required = _required_coverage(inv, media)
    tools = ffmpeg_version(ffmpeg)

    to_read = [str(dir_path / n) for n in inv["images"]] + [f["file"] for f in extracted]
    manifest = {"dir": str(dir_path), "note": fm, "media": media, "frames": extracted, "sampling": sampling,
                "originals_sha256": originals, "required_coverage": required,
                "created_at": c.now_stamp(), "tools": tools}
    (work / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    c.log(f"媒体：图片 {len(inv['images'])}，实况 {len(inv['live'])}，视频 {inv['video'] or '无'}；"
          f"抽帧 {len(extracted)}；待读 {len(to_read)} 个文件；降级 {len(degraded)}")
    return {
        "status": "ok", "dir": str(dir_path), "work_dir": str(work),
        # 不回显 url：总结不需要，且分享链接含 xsec_token
        "note": {k: fm.get(k) for k in ("type", "title", "author", "captured_at", "tags")},
        "note_text": note_text.split("\n---", 1)[-1].strip() if fm else note_text,
        "media": media, "frames": extracted, "sampling": sampling, "to_read": to_read,
        "audio": _audio_summary(media), "degraded": degraded,
        "required_coverage": required, "originals_sha256": originals, "tools": tools,
        "next": "Agent 逐个读取 to_read 的图片与视频保留帧（frames 含时间点 t_label 与相对上一保留帧变化的条带 "
                "changed_bands），结合 note_text 撰写总结正文（写到 work_dir/body.md），再运行 write --body；"
                "无法读取的维度用 --unread 标注",
    }


# ---------- 写入与校验 ----------

def render_summary(note: dict, cov: dict, body: str, originals: dict, tools: str,
                   transcript: str | None) -> str:
    lines = ["---",
             f"title: {json.dumps(note.get('title') or '', ensure_ascii=False)}",
             'source: "note.md"',
             f"generated_at: {json.dumps(c.now_stamp())}",
             f'generator: "Agent 多模态读取 + summarize_clip.py {VERSION}"',
             "coverage:"]
    for dim in DIMENSIONS:
        if dim in cov:
            lines.append(f"  {dim}: {json.dumps(cov[dim], ensure_ascii=False)}")
    if transcript:
        lines.append(f"transcript: {json.dumps(transcript, ensure_ascii=False)}")
    lines += ["originals_unchanged: true", "originals_sha256:"]
    lines += [f"  {name}: {h}" for name, h in originals.items()]
    lines += [f"tools: {json.dumps(tools, ensure_ascii=False)}", "---", "", body.strip(), ""]
    return "\n".join(lines)


def _read_body(body_path: str) -> str:
    if body_path == "-":
        return sys.stdin.read()
    p = Path(body_path)
    if not p.is_file():
        raise SummaryError("body-missing", f"正文文件不存在: {body_path}", "先把总结正文写到临时文件")
    return p.read_text(encoding="utf-8", errors="replace")


def write(dir_path: Path, body_path: str, read: list[str] | None = None,
          unread: list[str] | None = None, transcript: str | None = None, work_dir: str | Path | None = None,
          force: bool = False, clean: bool = True, ffmpeg: str | None = None) -> dict:
    """校验 coverage 与原件哈希后写入 summary.md（仅新增该文件）。"""
    dir_path = Path(dir_path)
    note_path = dir_path / "note.md"
    if not note_path.is_file():
        raise SummaryError("note-missing", f"条目目录缺少 note.md: {dir_path}", "先运行 redbook_clip.py 沉淀笔记")
    summary_path = dir_path / "summary.md"
    if summary_path.exists() and not force:
        raise SummaryError("summary-exists", "summary.md 已存在", "确认要覆盖时加 --force")

    body = _read_body(body_path)
    if not body.strip():
        raise SummaryError("body-empty", "总结正文为空", "撰写正文后再写入")
    cov = parse_coverage(read, unread)
    if any(v.startswith("unread:") for v in cov.values()) and "未读取" not in body:
        raise SummaryError("unread-section-missing", "声明了未读取维度，但正文没有「未读取」小节",
                           "按模板加「# 未读取维度与原因」并逐条写原因")

    fm = parse_front_matter(note_path.read_text(encoding="utf-8", errors="replace"))
    inv = inventory(dir_path)
    originals = {name: sha256_file(dir_path / name) for name in inv["originals"]}

    work = Path(work_dir) if work_dir else None
    manifest_path = work / "manifest.json" if work else None
    if manifest_path and manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if Path(manifest.get("dir", ".")).resolve() != dir_path.resolve():
            raise SummaryError("work-dir-mismatch", "work_dir 的 manifest 属于另一个条目目录",
                               "用本条目 prepare 输出的 work_dir，或不传 --work 直接 write")
        changed = [n for n, h in manifest.get("originals_sha256", {}).items()
                   if originals.get(n) != h]
        if changed:
            raise SummaryError("originals-changed", "prepare 之后原件被改动: " + ", ".join(changed),
                               "重新运行 prepare 并基于新原件重写总结")
        required = manifest.get("required_coverage") or _required_coverage(inv, manifest.get("media") or {})
        tools = manifest.get("tools") or ffmpeg_version(ffmpeg if ffmpeg is not None else find_ffmpeg())
    else:
        if ffmpeg is None:
            ffmpeg = find_ffmpeg()
        media, _, _, _ = _scan_media(dir_path, inv, ffmpeg, DEFAULT_FRAME_WIDTH, None)
        required = _required_coverage(inv, media)
        tools = ffmpeg_version(ffmpeg)
    validate_coverage(cov, required)

    transcript_src = None
    if transcript:
        tp = Path(transcript)
        if not tp.is_file():
            raise SummaryError("transcript-missing", f"转写文件不存在: {transcript}", "确认路径后重试")
        transcript_src = str(tp)

    content = render_summary(fm, cov, body, originals, tools, transcript_src)
    # 写入前再核一次哈希：front matter 的 originals_unchanged 必须是真实结果
    before_write = {name: sha256_file(dir_path / name) for name in inv["originals"]}
    if before_write != originals:
        raise SummaryError("originals-changed", "写入期间原件被改动: "
            + ", ".join(n for n in originals if before_write.get(n) != originals[n]),
            "重新 prepare 并基于新原件重写总结")
    tmp = dir_path / ".summary.md.part"
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(summary_path)

    after = {name: sha256_file(dir_path / name) for name in inv["originals"]}
    unchanged = after == originals
    cleaned = False
    if clean and work and work.exists():
        shutil.rmtree(work, ignore_errors=True)
        cleaned = not work.exists()
    c.log(f"summary.md 已写入；原件不变={unchanged}；临时目录已清理={cleaned}")
    return {"status": "ok", "dir": str(dir_path), "summary": str(summary_path),
            "coverage": cov, "required_coverage": required,
            "originals_unchanged": unchanged, "work_dir_cleaned": cleaned}


def verify(dir_path: Path) -> dict:
    """对照 summary.md 记录的哈希校验原件；changed/missing 为空即未变。"""
    dir_path = Path(dir_path)
    summary_path = dir_path / "summary.md"
    if not summary_path.is_file():
        raise SummaryError("summary-missing", f"缺少 summary.md: {dir_path}", "先运行 write 生成总结")
    expected = parse_front_matter(summary_path.read_text(encoding="utf-8", errors="replace")).get("originals_sha256")
    if not isinstance(expected, dict) or not expected:
        raise SummaryError("summary-no-hashes", "summary.md 未记录原件哈希，无法校验",
                           "用当前版本 summarize_clip.py 重新生成总结")
    changed = [n for n, h in expected.items() if (dir_path / n).is_file() and sha256_file(dir_path / n) != h]
    missing = [n for n in expected if not (dir_path / n).is_file()]
    return {"status": "ok" if not changed and not missing else "error",
            "dir": str(dir_path), "originals_unchanged": not changed and not missing,
            "checked": len(expected), "changed": changed, "missing": missing}


def clean(work_dir: str | Path) -> dict:
    work = Path(work_dir)
    existed = work.exists()
    if existed:
        shutil.rmtree(work, ignore_errors=True)
    return {"status": "ok", "work_dir": str(work), "removed": existed and not work.exists()}


# ---------- CLI ----------

def parse_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="小红书条目多模态总结：输入准备与 summary.md 写入")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare", help="解析 note.md、探测媒体、抽帧到临时目录，输出待读清单")
    p.add_argument("--dir", required=True, help="条目目录（含 note.md）")
    p.add_argument("--interval", type=float, default=None,
                   help="采样间隔秒（默认 2）；候选点 t=k*interval，候选数超 --max-frames 自动放大间隔、不足 --min-frames 自动缩小")
    p.add_argument("--max-frames", type=int, default=DEFAULT_MAX_FRAMES, help="候选帧上限（默认 30，硬上限 60）")
    p.add_argument("--min-frames", type=int, default=DEFAULT_MIN_FRAMES, help="候选帧下限（默认 6；去重后保留帧可少于该值）")
    p.add_argument("--frames", type=int, default=None,
                   help="（已废弃）按帧数算间隔，等价于 --interval 时长/N 且候选数固定为 N；与 --interval 互斥")
    p.add_argument("--frame-width", type=int, default=DEFAULT_FRAME_WIDTH, help="帧图最大宽度（默认 720）")
    p.add_argument("--work", help="临时目录（默认系统临时目录 redbook-summary-*）")
    w = sub.add_parser("write", help="校验 coverage 与原件后写入 summary.md")
    w.add_argument("--dir", required=True, help="条目目录")
    w.add_argument("--body", required=True, help="总结正文 Markdown 文件；- 表示 stdin")
    w.add_argument("--read", default="", help="已读维度，逗号分隔：text,images,video_frames,audio")
    w.add_argument("--unread", action="append", default=[], help="未读维度「维度：原因」，可多次")
    w.add_argument("--transcript", help="音频转写 txt 路径（可选，仅记录来源）")
    w.add_argument("--work", help="prepare 输出的临时目录（用于校验原件并清理）")
    w.add_argument("--force", action="store_true", help="覆盖已存在的 summary.md")
    w.add_argument("--no-clean", action="store_true", help="保留临时目录（默认写入后清理）")
    v = sub.add_parser("verify", help="对照 summary.md 记录的哈希校验原件未变")
    v.add_argument("--dir", required=True, help="条目目录")
    cl = sub.add_parser("clean", help="删除临时目录")
    cl.add_argument("--work", required=True, help="临时目录")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    c.setup_utf8()
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if args.cmd == "prepare":
            res = prepare(args.dir, args.frames, args.frame_width, args.work, interval=args.interval,
                          max_frames=args.max_frames, min_frames=args.min_frames)
        elif args.cmd == "write":
            res = write(args.dir, args.body, args.read.split(","), args.unread, args.transcript,
                        args.work, args.force, not args.no_clean)
        elif args.cmd == "verify":
            res = verify(args.dir)
            if not res["originals_unchanged"]:
                c.emit_json({**res, "error": {"code": "originals-changed",
                                              "message": f"原件已变化: {res['changed'] + res['missing']}",
                                              "hint": "summary.md 基于旧原件；核对后重新 prepare/write"}})
                return 2
        else:
            res = clean(args.work)
    except SummaryError as e:
        c.emit_json(c.fail(e.code, e.message, e.hint))
        return 2
    except Exception as e:  # noqa: BLE001 — 统一转 JSON，不吞堆栈信息
        c.emit_json(c.fail("summary-error", f"{type(e).__name__}: {e}", "查看 stderr 日志定位"))
        return 2
    c.emit_json(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
