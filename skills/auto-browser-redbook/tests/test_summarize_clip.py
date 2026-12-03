#!/usr/bin/env python3
"""test_summarize_clip.py — 多模态总结脚本的契约测试。

Given-When-Then 结构；覆盖：front matter 解析、媒体探测、采样间隔换算（上限/下限）、
条带差分与去重保留/丢弃、缩略图解码对齐、prepare 采样抽帧（去重、静止单帧、--frames
兼容、缩略图失败回退）、无媒体、损坏媒体、ffmpeg 缺失降级、coverage 完整性校验、
summary.md 写入与防覆盖、原件不变校验、临时目录清理。
纯标准库 unittest；需要 ffmpeg 的用例在无 ffmpeg 时自动跳过。

用法：
  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import summarize_clip as sc  # noqa: E402
import _common as c  # noqa: E402

FFMPEG = shutil.which("ffmpeg")
UNICODE_DIR = "30多万人围观的厨房光轴置物架❗后续来啦✨-03"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_note(dir_path: Path, note_type: str = "video", title: str = "测试标题",
               text: str = "正文内容 #话题") -> Path:
    """按 redbook_clip.build_note 的格式写 note.md（JSON 双引号标量 + CRLF）。"""
    fm = [
        "---",
        "platform: RedNote",
        f"type: {note_type}",
        f'title: {json.dumps(title, ensure_ascii=False)}',
        'author: "作者"',
        'url: "https://www.xiaohongshu.com/explore/abc?xsec_token=x"',
        'captured_at: "2026-11-30 17:27:42"',
        'path: "RedNote/20261130/x-01"',
        'tags: ["a", "b"]',
        "---",
        "",
        f"# {title}",
        "",
        '<video src="video.mp4" controls width="100%"></video>',
        "",
        text,
    ]
    p = dir_path / "note.md"
    p.write_bytes(("\r\n".join(fm) + "\r\n").encode("utf-8"))
    return p


def make_video(path: Path, duration: int = 3) -> None:
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error",
           "-f", "lavfi", "-i", f"testsrc=duration={duration}:size=320x240:rate=10",
           "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", "-y", str(path)]
    subprocess.run(cmd, check=True, capture_output=True)


def make_video_switch(path: Path, duration: float = 3, switch_at: float = 1.2) -> None:
    """前段纯黑、switch_at 起纯白（10fps，无音轨）；切换点不落在整秒，便于验证取帧对齐。"""
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error",
           "-f", "lavfi", "-i", f"color=black:s=320x240:r=10:d={switch_at}",
           "-f", "lavfi", "-i", f"color=white:s=320x240:r=10:d={duration - switch_at}",
           "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-y", str(path)]
    subprocess.run(cmd, check=True, capture_output=True)


def make_video_static(path: Path, duration: float = 3, color: str = "black") -> None:
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
           "-i", f"color=c={color}:s=320x240:r=10:d={duration}",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-y", str(path)]
    subprocess.run(cmd, check=True, capture_output=True)


def make_image(path: Path) -> None:
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
           "-i", "color=c=red:s=320x240", "-frames:v", "1", "-y", str(path)]
    subprocess.run(cmd, check=True, capture_output=True)


def thumb(gray: int) -> bytes:
    """纯色 32×32 灰度缩略图。"""
    return bytes([gray]) * sc.THUMB_BYTES


def mean_gray(b: bytes) -> float:
    return sum(b) / len(b)


class FrontMatterTest(unittest.TestCase):
    """parse_front_matter：JSON 双引号标量、数组、CRLF、无 front matter。"""

    def test_parses_fields_with_crlf(self):
        # Given
        text = ('---\r\ntype: video\r\ntitle: "标题❗"\r\nauthor: "a"\r\n'
                'tags: ["x", "y"]\r\n---\r\n# 标题\r\n正文')
        # When
        fm = sc.parse_front_matter(text)
        # Then
        self.assertEqual(fm["type"], "video")
        self.assertEqual(fm["title"], "标题❗")
        self.assertEqual(fm["tags"], ["x", "y"])
        self.assertEqual(fm["author"], "a")

    def test_empty_when_missing(self):
        # Given
        text = "# 无 front matter\n正文"
        # When
        fm = sc.parse_front_matter(text)
        # Then
        self.assertEqual(fm, {})


@unittest.skipUnless(FFMPEG, "需要 ffmpeg")
class ProbeTest(unittest.TestCase):
    """probe_media：视频/图片探测、损坏文件不抛异常、ffmpeg 缺失降级。"""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def test_probe_video(self):
        # Given
        v = self.dir / "video.mp4"
        make_video(v)
        # When
        info = sc.probe_media(FFMPEG, v)
        # Then
        self.assertTrue(info["probe_ok"], info)
        self.assertEqual(info["kind"], "video")
        self.assertAlmostEqual(info["duration"], 3.0, delta=0.3)
        self.assertEqual((info["width"], info["height"]), (320, 240))
        self.assertEqual(info["video_codec"], "h264")
        self.assertEqual(info["audio_codec"], "aac")
        self.assertTrue(info["audio_track"])

    def test_probe_image(self):
        # Given
        img = self.dir / "img-01.jpg"
        make_image(img)
        # When
        info = sc.probe_media(FFMPEG, img)
        # Then
        self.assertTrue(info["probe_ok"], info)
        self.assertEqual(info["kind"], "image")
        self.assertEqual((info["width"], info["height"]), (320, 240))
        self.assertIsNone(info["audio_track"])

    def test_probe_corrupt_file_does_not_raise(self):
        # Given
        bad = self.dir / "video.mp4"
        bad.write_bytes(os.urandom(4096))
        # When
        info = sc.probe_media(FFMPEG, bad)
        # Then
        self.assertFalse(info["probe_ok"])
        self.assertTrue(info["error"])
        # 随机字节时 ffmpeg 的报错行不固定（mov 误判 → moov atom not found；否则 Invalid data）
        self.assertTrue(any(k in info["error"] for k in ("moov atom not found", "Invalid data")),
                        info["error"])
        self.assertNotIn("low score", info["error"])
        self.assertIsNone(info["audio_track"])

    def test_probe_without_ffmpeg_degrades(self):
        # Given
        v = self.dir / "video.mp4"
        v.write_bytes(b"x" * 16)
        # When
        info = sc.probe_media(None, v)
        # Then
        self.assertFalse(info["probe_ok"])
        self.assertIn("ffmpeg", info["error"])
        self.assertIsNone(info["audio_track"])


class InventoryTest(unittest.TestCase):
    """inventory：识别静态图、实况视频、主视频；忽略 dump-video.json 与 summary.md。"""

    def test_inventory(self):
        # Given
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for name in ("note.md", "img-01.webp", "img-01-live.mp4", "img-02.jpg",
                         "video.mp4", "dump-video.json", "summary.md"):
                (d / name).write_bytes(b"x")
            # When
            inv = sc.inventory(d)
            # Then
            self.assertEqual(inv["images"], ["img-01.webp", "img-02.jpg"])
            self.assertEqual(inv["live"], ["img-01-live.mp4"])
            self.assertEqual(inv["video"], "video.mp4")
            self.assertEqual(sorted(inv["originals"]),
                             ["img-01-live.mp4", "img-01.webp", "img-02.jpg",
                              "note.md", "video.mp4"])


class SamplingPlanTest(unittest.TestCase):
    """plan_sampling：候选数 = ceil(duration/interval)，超出 [min, max] 时换算间隔。"""

    def test_default_interval_on_test_clip_length(self):
        # Given：测试条目 50.69s / 2s
        # When
        interval, n = sc.plan_sampling(50.69, 2, 30, 6)
        # Then
        self.assertEqual(interval, 2)
        self.assertEqual(n, 26)

    def test_enlarge_interval_when_over_max(self):
        # Given：100s / 2s = 50 候选 > 30
        # When
        interval, n = sc.plan_sampling(100, 2, 30, 6)
        # Then
        self.assertAlmostEqual(interval, 100 / 30)
        self.assertEqual(n, 30)

    def test_shrink_interval_when_under_min(self):
        # Given：3s / 2s = 2 候选 < 6
        # When
        interval, n = sc.plan_sampling(3, 2, 30, 6)
        # Then
        self.assertEqual(interval, 0.5)
        self.assertEqual(n, 6)

    def test_zero_duration_has_no_candidates(self):
        # When
        interval, n = sc.plan_sampling(0, 2)
        # Then
        self.assertEqual((interval, n), (2, 0))

    def test_rejects_non_positive_or_nan_interval(self):
        # When / Then
        for bad in (0, -1, float("nan"), float("inf")):
            with self.subTest(interval=bad), self.assertRaises(sc.SummaryError) as ctx:
                sc.plan_sampling(10, bad)
            self.assertEqual(ctx.exception.code, "sampling-bad-interval")

    def test_clamps_bounds(self):
        # Given：max 上限 60、min ≥ 1；min > max 时 min 收敛到 max
        # When
        _, n1 = sc.plan_sampling(10, 2, max_frames=1000, min_frames=0)
        _, n2 = sc.plan_sampling(200, 0.5, max_frames=1000, min_frames=0)
        interval3, n3 = sc.plan_sampling(10, 2, max_frames=3, min_frames=6)
        # Then
        self.assertEqual(n1, 5)
        self.assertEqual(n2, sc.MAX_FRAMES_LIMIT)
        self.assertAlmostEqual(interval3, 10 / 3)
        self.assertEqual(n3, 3)


class BandDiffTest(unittest.TestCase):
    """band_diffs：8 条横带平均绝对差；带 0 在顶部。"""

    def test_identical_frames_zero(self):
        # When
        diffs = sc.band_diffs(thumb(100), thumb(100))
        # Then
        self.assertEqual(diffs, [0.0] * sc.THUMB_BANDS)

    def test_single_band_reports_only_that_band(self):
        # Given：第 5 带（字节 5*128..6*128）由 100 → 160
        cur = bytearray(thumb(100))
        px = sc.THUMB_BYTES // sc.THUMB_BANDS
        cur[5 * px:6 * px] = bytes([160]) * px
        # When
        diffs = sc.band_diffs(thumb(100), bytes(cur))
        # Then
        self.assertEqual(diffs[5], 60.0)
        self.assertEqual([d for i, d in enumerate(diffs) if i != 5], [0.0] * 7)

    def test_band_zero_is_top_rows(self):
        # Given：只改前 4 行（顶部）
        cur = bytearray(thumb(0))
        cur[0:128] = bytes([255]) * 128
        # When
        diffs = sc.band_diffs(thumb(0), bytes(cur))
        # Then
        self.assertEqual(diffs[0], 255.0)
        self.assertEqual(diffs[1:], [0.0] * 7)


class SelectKeptTest(unittest.TestCase):
    """select_kept：首帧必保留；与上一保留帧任一条带超阈值即保留；静止只留一帧。"""

    def test_static_keeps_first_frame_only(self):
        # Given
        thumbs = [thumb(50)] * 5
        # When
        kept = sc.select_kept(thumbs)
        # Then
        self.assertEqual(kept, [{"index": 0, "changed_bands": []}])

    def test_keeps_changes_and_resets_reference(self):
        # Given：A A B B A → 保留 0、2、4
        thumbs = [thumb(50), thumb(50), thumb(200), thumb(200), thumb(50)]
        # When
        kept = sc.select_kept(thumbs)
        # Then
        self.assertEqual([k["index"] for k in kept], [0, 2, 4])
        self.assertEqual(kept[0]["changed_bands"], [])
        self.assertEqual(kept[1]["changed_bands"], list(range(sc.THUMB_BANDS)))
        self.assertEqual(kept[2]["changed_bands"], list(range(sc.THUMB_BANDS)))

    def test_partial_band_change_lists_band(self):
        # Given：只改第 7 带（底部，模拟字幕区变化）
        cur = bytearray(thumb(50))
        px = sc.THUMB_BYTES // sc.THUMB_BANDS
        cur[7 * px:] = bytes([50 + 80]) * px
        # When
        kept = sc.select_kept([thumb(50), bytes(cur)])
        # Then
        self.assertEqual(kept[1]["index"], 1)
        self.assertEqual(kept[1]["changed_bands"], [7])

    def test_threshold_boundary(self):
        # Given：第 2 带差 12（等于阈值，不保留）与 13（超过阈值，保留）
        px = sc.THUMB_BYTES // sc.THUMB_BANDS

        def with_band2(delta):
            cur = bytearray(thumb(50))
            cur[2 * px:3 * px] = bytes([50 + delta]) * px
            return bytes(cur)
        # When
        kept_eq = sc.select_kept([thumb(50), with_band2(12)])
        kept_over = sc.select_kept([thumb(50), with_band2(13)])
        # Then
        self.assertEqual([k["index"] for k in kept_eq], [0])
        self.assertEqual([k["index"] for k in kept_over], [0, 1])

    def test_threshold_constant_matches_test_clip_tuning(self):
        # Then：默认阈值常量存在且在 0–255 内（按测试条目 00:04–00:12 字幕片段调出）
        self.assertGreater(sc.BAND_DIFF_THRESHOLD, 0)
        self.assertLess(sc.BAND_DIFF_THRESHOLD, 255)


@unittest.skipUnless(FFMPEG, "需要 ffmpeg")
class ThumbnailDecodeTest(unittest.TestCase):
    """decode_thumbnails：一次解码出 32×32 灰度序列；第 k 张为 t=k*interval 时刻显示的帧。"""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def test_count_and_alignment(self):
        # Given：黑 0–1.2s，白 1.2–3s；间隔 1s → 槽 0/1 为黑，槽 2 为白
        v = self.dir / "video.mp4"
        make_video_switch(v, switch_at=1.2)
        # When
        thumbs = sc.decode_thumbnails(FFMPEG, v, 1.0, 3.0)
        # Then
        self.assertEqual(len(thumbs), 3)
        self.assertTrue(all(len(t) == sc.THUMB_BYTES for t in thumbs))
        self.assertLess(mean_gray(thumbs[0]), 40)
        self.assertLess(mean_gray(thumbs[1]), 40, "round=up 下 t=1.0 应取 ≤1.0s 的黑帧")
        self.assertGreater(mean_gray(thumbs[2]), 200)

    def test_corrupt_file_returns_empty(self):
        # Given
        bad = self.dir / "video.mp4"
        bad.write_bytes(os.urandom(2048))
        # When
        thumbs = sc.decode_thumbnails(FFMPEG, bad, 1.0, 3.0)
        # Then
        self.assertEqual(thumbs, [])


class PrepareTest(unittest.TestCase):
    """prepare：采样+去重抽帧、静止单帧、--frames 兼容、缩略图失败回退、降级、原件不变。"""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.dir = self.root / "clips" / UNICODE_DIR
        self.dir.mkdir(parents=True)
        self.work = self.root / "work"  # 不落系统临时目录，随 TemporaryDirectory 一起清理

    def tearDown(self):
        self.td.cleanup()

    def prepare(self, **kw):
        return sc.prepare(self.dir, work_dir=self.work, **kw)

    def test_no_media(self):
        # Given
        write_note(self.dir, note_type="normal")
        # When
        res = self.prepare()
        # Then
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["media"]["images"], [])
        self.assertIsNone(res["media"]["video"])
        self.assertEqual(res["frames"], [])
        self.assertIsNone(res["sampling"])
        self.assertIn("note.md", res["originals_sha256"])
        self.assertTrue((Path(res["work_dir"]) / "manifest.json").is_file())
        self.assertEqual(res["required_coverage"], ["text"])

    @unittest.skipUnless(FFMPEG, "需要 ffmpeg")
    def test_video_sampled_and_deduplicated(self):
        # Given：黑 0–1.2s → 白；间隔 1s、下限 1 → 候选 0/1/2，保留 0 与 2
        write_note(self.dir)
        make_video_switch(self.dir / "video.mp4", switch_at=1.2)
        before = {p.name: sha256(p) for p in self.dir.iterdir()}
        # When
        res = self.prepare(interval=1, min_frames=1, frame_width=320)
        # Then
        self.assertEqual([f["t_sec"] for f in res["frames"]], [0.0, 2.0])
        self.assertEqual([f["t_label"] for f in res["frames"]], ["00:00", "00:02"])
        self.assertEqual(res["frames"][0]["changed_bands"], [])
        self.assertEqual(res["frames"][1]["changed_bands"], list(range(sc.THUMB_BANDS)))
        self.assertEqual(res["sampling"], {"interval": 1.0, "max_frames": 30, "kept": 2, "candidates": 3})
        for f in res["frames"]:
            self.assertTrue(Path(f["file"]).is_file() and Path(f["file"]).stat().st_size > 0, f)
            self.assertEqual(f["source"], "video.mp4")
            self.assertFalse(Path(f["file"]).resolve().is_relative_to(self.dir.resolve()))
        self.assertEqual(res["to_read"], [f["file"] for f in res["frames"]])
        manifest = json.loads((Path(res["work_dir"]) / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["sampling"], res["sampling"])
        self.assertEqual(manifest["frames"], res["frames"])
        self.assertFalse(res["media"]["video"]["audio_track"])
        self.assertEqual(sorted(res["required_coverage"]), ["text", "video_frames"])
        self.assertEqual(res["degraded"], [])
        after = {p.name: sha256(p) for p in self.dir.iterdir()}
        self.assertEqual(before, after)

    @unittest.skipUnless(FFMPEG, "需要 ffmpeg")
    def test_static_video_keeps_single_frame(self):
        # Given：静止黑场 3s
        write_note(self.dir)
        make_video_static(self.dir / "video.mp4")
        # When
        res = self.prepare(interval=1, min_frames=1)
        # Then
        self.assertEqual(len(res["frames"]), 1)
        self.assertEqual(res["frames"][0]["t_sec"], 0.0)
        self.assertEqual(res["sampling"]["kept"], 1)
        self.assertEqual(res["sampling"]["candidates"], 3)

    @unittest.skipUnless(FFMPEG, "需要 ffmpeg")
    def test_min_frames_shrinks_interval(self):
        # Given：3s 视频、默认下限 6 → 间隔 0.5s，候选 6；白帧自 1.2s 起 → 保留 t=0 与 t=1.5
        write_note(self.dir)
        make_video_switch(self.dir / "video.mp4", switch_at=1.2)
        # When
        res = self.prepare(interval=2)
        # Then
        self.assertEqual(res["sampling"]["interval"], 0.5)
        self.assertEqual(res["sampling"]["candidates"], 6)
        self.assertEqual([f["t_sec"] for f in res["frames"]], [0.0, 1.5])

    @unittest.skipUnless(FFMPEG, "需要 ffmpeg")
    def test_frames_option_is_deprecated_alias(self):
        # Given：--frames 3 ≡ 按帧数算间隔（候选 3，不再按上下限换算）
        write_note(self.dir)
        make_video(self.dir / "video.mp4")
        # When
        res = self.prepare(frames=3)
        # Then
        self.assertEqual(res["sampling"]["interval"], 1.0)
        self.assertEqual(res["sampling"]["candidates"], 3)
        self.assertEqual(res["sampling"]["max_frames"], 3)
        self.assertEqual(len(res["frames"]), res["sampling"]["kept"])
        self.assertTrue(1 <= res["sampling"]["kept"] <= 3)

    def test_frames_and_interval_conflict(self):
        # Given
        write_note(self.dir)
        # When / Then
        with self.assertRaises(sc.SummaryError) as ctx:
            self.prepare(frames=3, interval=1)
        self.assertEqual(ctx.exception.code, "frames-interval-conflict")

    @unittest.skipUnless(FFMPEG, "需要 ffmpeg")
    def test_bad_interval_rejected_through_prepare(self):
        # Given
        write_note(self.dir)
        make_video_static(self.dir / "video.mp4")
        # When / Then
        with self.assertRaises(sc.SummaryError) as ctx:
            self.prepare(interval=0)
        self.assertEqual(ctx.exception.code, "sampling-bad-interval")

    @unittest.skipUnless(FFMPEG, "需要 ffmpeg")
    def test_thumbnail_failure_falls_back_to_all_candidates(self):
        # Given：缩略图解码失败 → 不去重，按候选点全量抽取并记降级
        write_note(self.dir)
        make_video_switch(self.dir / "video.mp4", switch_at=1.2)
        orig = sc.decode_thumbnails
        sc.decode_thumbnails = lambda *a, **k: []
        try:
            # When
            res = self.prepare(interval=1, min_frames=1)
        finally:
            sc.decode_thumbnails = orig
        # Then
        self.assertEqual([f["t_sec"] for f in res["frames"]], [0.0, 1.0, 2.0])
        self.assertTrue(all(f["changed_bands"] == [] for f in res["frames"]))
        self.assertEqual(res["sampling"]["candidates"], 3)
        self.assertEqual(res["sampling"]["kept"], 3)
        self.assertTrue(any("缩略图" in d for d in res["degraded"]), res["degraded"])

    @unittest.skipUnless(FFMPEG, "需要 ffmpeg")
    def test_corrupt_video_degrades(self):
        # Given
        write_note(self.dir)
        (self.dir / "video.mp4").write_bytes(os.urandom(2048))
        # When
        res = self.prepare()
        # Then
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["frames"], [])
        self.assertIsNone(res["sampling"])
        self.assertFalse(res["media"]["video"]["probe_ok"])
        self.assertTrue(res["degraded"])
        self.assertIn("video_frames", res["required_coverage"])
        self.assertIn("audio", res["required_coverage"])

    @unittest.skipUnless(FFMPEG, "需要 ffmpeg")
    def test_image_dimensions_probed(self):
        # Given
        write_note(self.dir, note_type="normal")
        make_image(self.dir / "img-01.jpg")
        # When
        res = self.prepare()
        # Then
        self.assertEqual(res["media"]["images"][0]["file"], "img-01.jpg")
        self.assertEqual(res["media"]["images"][0]["width"], 320)
        self.assertEqual(res["required_coverage"], ["text", "images"])

    @unittest.skipUnless(FFMPEG, "需要 ffmpeg")
    def test_live_photo_single_frame(self):
        # Given：实况视频只取中间 1 帧，不参与采样去重
        write_note(self.dir, note_type="normal")
        make_video_static(self.dir / "img-01-live.mp4")
        # When
        res = self.prepare()
        # Then
        self.assertEqual(len(res["frames"]), 1)
        self.assertEqual(res["frames"][0]["source"], "img-01-live.mp4")
        self.assertEqual(res["frames"][0]["changed_bands"], [])
        self.assertIsNone(res["sampling"])
        self.assertIn("video_frames", res["required_coverage"])

    def test_missing_note_raises(self):
        # Given：空目录
        # When / Then
        with self.assertRaises(sc.SummaryError) as ctx:
            self.prepare()
        self.assertEqual(ctx.exception.code, "note-missing")

    def test_no_ffmpeg_degrades_video(self):
        # Given
        write_note(self.dir)
        (self.dir / "video.mp4").write_bytes(b"x" * 16)
        orig = sc.find_ffmpeg
        sc.find_ffmpeg = lambda: None
        try:
            # When
            res = self.prepare()
        finally:
            sc.find_ffmpeg = orig
        # Then
        self.assertEqual(res["frames"], [])
        self.assertIsNone(res["sampling"])
        self.assertFalse(res["media"]["video"]["probe_ok"])
        self.assertIn("ffmpeg", res["media"]["video"]["error"])


class CoverageTest(unittest.TestCase):
    """parse_coverage / validate_coverage：维度完整，缺失报错。"""

    def test_parse_read_unread(self):
        # Given
        # When
        cov = sc.parse_coverage(["text", "images"], ["audio：未转写（无工具）", "video_frames: 损坏"])
        # Then
        self.assertEqual(cov["text"], "read")
        self.assertEqual(cov["images"], "read")
        self.assertEqual(cov["audio"], "unread:未转写（无工具）")
        self.assertEqual(cov["video_frames"], "unread:损坏")

    def test_validate_missing_dim(self):
        # Given
        cov = sc.parse_coverage(["text"], [])
        # When / Then
        with self.assertRaises(sc.SummaryError) as ctx:
            sc.validate_coverage(cov, ["text", "video_frames", "audio"])
        self.assertEqual(ctx.exception.code, "coverage-incomplete")
        self.assertIn("video_frames", ctx.exception.message)

    def test_validate_all_declared(self):
        # Given
        cov = sc.parse_coverage(["text", "video_frames"], ["audio：未转写"])
        # When
        sc.validate_coverage(cov, ["text", "video_frames", "audio"])  # Then：不抛异常


class WriteTest(unittest.TestCase):
    """write：生成 summary.md、防覆盖、body 校验、清理临时目录、原件不变。"""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.dir = self.root / "clips" / "x-01"
        self.dir.mkdir(parents=True)
        self.work = self.root / "work"
        self.body = self.root / "body.md"
        self.body.write_text(
            "# 内容概要\n\n测试。\n\n# 未读取维度与原因\n\n- 音频：未转写（无工具）\n",
            encoding="utf-8")

    def tearDown(self):
        self.td.cleanup()

    def test_write_summary(self):
        # Given
        write_note(self.dir, note_type="normal", title="标题A")
        prep = sc.prepare(self.dir, work_dir=self.work)
        before = {p.name: sha256(p) for p in self.dir.iterdir()}
        # When
        res = sc.write(self.dir, str(self.body), read=["text"], unread=[],
                       work_dir=prep["work_dir"])
        # Then
        self.assertEqual(res["status"], "ok")
        summary = self.dir / "summary.md"
        self.assertTrue(summary.is_file())
        fm = sc.parse_front_matter(summary.read_text(encoding="utf-8"))
        self.assertEqual(fm["title"], "标题A")
        self.assertEqual(fm["coverage"]["text"], "read")
        self.assertTrue(fm["originals_unchanged"])
        self.assertEqual(sorted(fm["originals_sha256"]), sorted(before))
        self.assertIn("# 内容概要", summary.read_text(encoding="utf-8"))
        self.assertTrue(res["originals_unchanged"])
        self.assertFalse(Path(prep["work_dir"]).exists())

    def test_refuses_overwrite_without_force(self):
        # Given
        write_note(self.dir, note_type="normal")
        sc.write(self.dir, str(self.body), read=["text"])
        # When / Then
        with self.assertRaises(sc.SummaryError) as ctx:
            sc.write(self.dir, str(self.body), read=["text"])
        self.assertEqual(ctx.exception.code, "summary-exists")
        # When：--force
        res = sc.write(self.dir, str(self.body), read=["text"], force=True)
        # Then
        self.assertEqual(res["status"], "ok")

    def test_rejects_empty_body(self):
        # Given
        write_note(self.dir, note_type="normal")
        empty = self.root / "empty.md"
        empty.write_text("  \n", encoding="utf-8")
        # When / Then
        with self.assertRaises(sc.SummaryError) as ctx:
            sc.write(self.dir, str(empty), read=["text"])
        self.assertEqual(ctx.exception.code, "body-empty")

    def test_rejects_missing_transcript(self):
        # Given
        write_note(self.dir, note_type="normal")
        # When / Then
        with self.assertRaises(sc.SummaryError) as ctx:
            sc.write(self.dir, str(self.body), read=["text"],
                     transcript=str(self.root / "nope.txt"))
        self.assertEqual(ctx.exception.code, "transcript-missing")

    def test_rejects_unread_without_section(self):
        # Given
        write_note(self.dir, note_type="normal")
        bad_body = self.root / "bad.md"
        bad_body.write_text(self.body.read_text(encoding="utf-8").replace("未读取维度与原因", "其他"),
                            encoding="utf-8")
        # When / Then：声明了未读取维度但正文没有「未读取」小节
        with self.assertRaises(sc.SummaryError) as ctx:
            sc.write(self.dir, str(bad_body), read=["text"], unread=["images：宿主不支持读图"])
        self.assertEqual(ctx.exception.code, "unread-section-missing")

    def test_originals_changed_since_prepare_refused(self):
        # Given
        write_note(self.dir, note_type="normal")
        prep = sc.prepare(self.dir, work_dir=self.work)
        (self.dir / "note.md").write_text("改动了", encoding="utf-8")
        # When / Then
        with self.assertRaises(sc.SummaryError) as ctx:
            sc.write(self.dir, str(self.body), read=["text"], work_dir=prep["work_dir"])
        self.assertEqual(ctx.exception.code, "originals-changed")
        shutil.rmtree(self.work, ignore_errors=True)

    def test_work_dir_of_other_clip_refused(self):
        # Given：manifest 属于另一个条目目录
        write_note(self.dir, note_type="normal")
        other = self.root / "clips" / "x-02"
        other.mkdir()
        write_note(other, note_type="normal")
        sc.prepare(other, work_dir=self.work)
        # When / Then
        with self.assertRaises(sc.SummaryError) as ctx:
            sc.write(self.dir, str(self.body), read=["text"], work_dir=self.work)
        self.assertEqual(ctx.exception.code, "work-dir-mismatch")
        shutil.rmtree(self.work, ignore_errors=True)


class VerifyTest(unittest.TestCase):
    """verify：对照 summary.md 记录的哈希；篡改可检出。"""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.dir = Path(self.td.name) / "x-01"
        self.dir.mkdir()
        write_note(self.dir, note_type="normal")
        body = Path(self.td.name) / "body.md"
        body.write_text("# 内容概要\n\nx\n", encoding="utf-8")
        sc.write(self.dir, str(body), read=["text"])

    def tearDown(self):
        self.td.cleanup()

    def test_unchanged(self):
        # When
        res = sc.verify(self.dir)
        # Then
        self.assertTrue(res["originals_unchanged"])
        self.assertEqual(res["changed"], [])

    def test_tamper_detected(self):
        # Given
        (self.dir / "note.md").write_text("篡改", encoding="utf-8")
        # When
        res = sc.verify(self.dir)
        # Then
        self.assertFalse(res["originals_unchanged"])
        self.assertEqual(res["changed"], ["note.md"])

    def test_missing_summary_raises(self):
        # Given
        (self.dir / "summary.md").unlink()
        # When / Then
        with self.assertRaises(sc.SummaryError) as ctx:
            sc.verify(self.dir)
        self.assertEqual(ctx.exception.code, "summary-missing")


class WorkDirLocationTest(unittest.TestCase):
    """规则 11：默认临时目录落在运行时工作空间 .agents/out/YYYYMMDD/auto-browser-redbook/tmp/，不放系统 TEMP。"""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def test_default_work_parent_is_under_workspace_out_dir(self):
        # When
        parent = sc.default_work_parent(self.root)
        # Then
        expected = self.root / ".agents" / "out" / c.local_date_str() / "auto-browser-redbook" / "tmp"
        self.assertEqual(parent, expected)
        self.assertTrue(parent.is_dir(), "父目录已创建")

    def test_prepare_without_work_dir_stays_in_the_workspace(self):
        # Given
        entry = self.root / "clips" / "entry"
        entry.mkdir(parents=True)
        write_note(entry, note_type="normal")
        cwd = os.getcwd()
        try:
            os.chdir(self.root)
            with mock.patch("summarize_clip.tempfile.mkdtemp", wraps=tempfile.mkdtemp) as mkdtemp:
                res = sc.prepare(entry)
        finally:
            os.chdir(cwd)
        # Then
        self.assertTrue(mkdtemp.call_args.kwargs.get("dir"), "mkdtemp 必须带 dir=，不得落系统 TEMP")
        self.assertTrue(Path(res["work_dir"]).is_relative_to(self.root / ".agents" / "out"), res["work_dir"])


if __name__ == "__main__":
    unittest.main()
