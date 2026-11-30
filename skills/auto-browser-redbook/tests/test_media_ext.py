#!/usr/bin/env python3
"""test_media_ext.py — 媒体扩展名推断与下载落盘契约。

Given-When-Then 结构；覆盖：URL 带扩展名、URL 不带扩展名但响应带 Content-Type、
两者都没有时回退 jpg。纯标准库 unittest，直接 `python -m unittest` 运行。

用法：
  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import redbook_clip as rc  # noqa: E402


class GuessExtTest(unittest.TestCase):
    """guess_ext：按 URL 后缀 → Content-Type → 默认 jpg 的顺序推断。"""

    def test_url_suffix_jpg(self):
        # Given
        url = "https://sns-webpic.xhscdn.com/abc/def.jpeg?x-expires=1"
        # When
        ext = rc.guess_ext(url, None)
        # Then
        self.assertEqual(ext, "jpg")

    def test_url_suffix_webp(self):
        # Given
        url = "https://sns-webpic.xhscdn.com/abc/def.webp"
        # When
        ext = rc.guess_ext(url, None)
        # Then
        self.assertEqual(ext, "webp")

    def test_content_type_when_url_has_no_suffix(self):
        # Given：小红书 CDN 常见形态，URL 无扩展名
        url = "https://sns-webpic-qc.xhscdn.com/202611/abc/def!nd_dft_wgth_2_3"
        # When
        ext = rc.guess_ext(url, "image/webp")
        # Then
        self.assertEqual(ext, "webp")

    def test_content_type_ignored_when_url_has_suffix(self):
        # Given：URL 后缀优先于响应头
        url = "https://xhscdn.com/a/b.png"
        # When
        ext = rc.guess_ext(url, "image/jpeg")
        # Then
        self.assertEqual(ext, "png")

    def test_default_jpg_when_unknown(self):
        # Given
        url = "https://xhscdn.com/a/b"
        # When
        ext = rc.guess_ext(url, "application/octet-stream")
        # Then
        self.assertEqual(ext, "jpg")


class _FakeResp:
    def __init__(self, body: bytes, content_type: str | None):
        self._body = body
        self.headers = {"Content-Type": content_type} if content_type else {}

    def read(self, n: int = -1) -> bytes:
        chunk, self._body = self._body[:n], self._body[n:]
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class DownloadTest(unittest.TestCase):
    """download：返回 (字节数, Content-Type)，并真实落盘。"""

    def test_download_returns_size_and_content_type(self):
        # Given
        payload = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 8
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "img-01.webp"
            orig = rc.urllib.request.urlopen

            def fake_urlopen(req, timeout=0):
                return _FakeResp(payload, "image/webp")

            rc.urllib.request.urlopen = fake_urlopen
            try:
                # When
                size, ctype = rc.download("https://xhscdn.com/x", dest, 5)
            finally:
                rc.urllib.request.urlopen = orig
            # Then
            self.assertEqual(size, len(payload))
            self.assertEqual(ctype, "image/webp")
            self.assertEqual(dest.read_bytes(), payload)


class SaveFlowExtTest(unittest.TestCase):
    """save_flow：URL 无扩展名时按真实 Content-Type 命名，不误写 .jpg。"""

    def test_image_named_by_content_type(self):
        # Given
        data = {"title": "t", "noteType": "normal", "text": "x", "tags": [],
                "images": [{"url": "https://xhscdn.com/no-ext", "live": False, "liveVideo": ""}],
                "video": None}
        with tempfile.TemporaryDirectory() as td:
            calls = []

            def fake_download(url, dest, timeout_sec=0):
                calls.append(dest.name)
                dest.write_bytes(b"RIFF\x00\x00\x00\x00WEBPVP8 ")
                return len(b"RIFF\x00\x00\x00\x00WEBPVP8 "), "image/webp"

            orig = rc.download
            rc.download = fake_download
            try:
                # When
                result = rc.save_flow(None, data, Path(td), 5)
            finally:
                rc.download = orig
            # Then：下载时落临时名，完成后按 Content-Type 改为最终名
            self.assertEqual(calls, ["img-01.part"])
            self.assertEqual(sorted(p.name for p in Path(result["dir"]).iterdir()),
                             ["img-01.webp", "note.md"])
            self.assertIn("img-01.webp", result["files"])
            note = (Path(result["dir"]) / "note.md").read_text(encoding="utf-8")
            self.assertIn("![img-01](img-01.webp)", note)


if __name__ == "__main__":
    unittest.main()
