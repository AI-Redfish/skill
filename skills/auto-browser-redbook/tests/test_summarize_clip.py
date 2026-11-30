#!/usr/bin/env python3
"""test_summarize_clip.py — 多模态总结脚本的契约测试。

Given-When-Then 结构；覆盖：front matter 解析、媒体探测与抽帧、无媒体、损坏媒体、
ffmpeg 缺失降级、coverage 完整性校验、summary.md 写入与防覆盖、原件不变校验、临时目录清理。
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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import summarize_clip as sc  # noqa: E402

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


def make_image(path: Path) -> None:
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
           "-i", "color=c=red:s=320x240", "-frames:v", "1", "-y", str(path)]
    subprocess.run(cmd, check=True, capture_output=True)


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


class PrepareTest(unittest.TestCase):
    """prepare：无媒体、视频抽帧、损坏视频降级、缺 note.md 报错、原件哈希记录。"""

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
        self.assertIn("note.md", res["originals_sha256"])
        self.assertTrue((Path(res["work_dir"]) / "manifest.json").is_file())
        self.assertEqual(res["required_coverage"], ["text"])

    @unittest.skipUnless(FFMPEG, "需要 ffmpeg")
    def test_video_frames_extracted(self):
        # Given
        write_note(self.dir)
        make_video(self.dir / "video.mp4")
        before = {p.name: sha256(p) for p in self.dir.iterdir()}
        # When
        res = self.prepare(frames=3, frame_width=320)
        # Then
        self.assertEqual(len(res["frames"]), 3, res)
        times = [f["t_sec"] for f in res["frames"]]
        self.assertEqual(times, sorted(times))
        self.assertTrue(all(0 < t < 3.0 for t in times))
        for f in res["frames"]:
            self.assertTrue(Path(f["file"]).is_file(), f)
            self.assertFalse(Path(f["file"]).resolve().is_relative_to(self.dir.resolve()))
        self.assertTrue(res["media"]["video"]["audio_track"])
        self.assertIsNone(res["audio"]["transcript"])
        self.assertEqual(sorted(res["required_coverage"]), ["audio", "text", "video_frames"])
        after = {p.name: sha256(p) for p in self.dir.iterdir()}
        self.assertEqual(before, after)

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


if __name__ == "__main__":
    unittest.main()
