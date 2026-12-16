"""Fetch reference images from the web without a browser.

When to use: asset-3d-pipeline workflow step "gather reference images".
Replaces browser-based image search; run from any shell.
Requires only the Python standard library (no pip installs).

Usage:
  python fetch_reference_images.py --query "piccolo dragon ball figurine" \
      --count 5 --out ./refs [--engine auto|ddg|bing]

Output: downloads up to --count real image files (jpg/png/webp, >=10 KB)
into --out, named ref-01.jpg ... Prints a JSON status line on success.
Exit codes: 0 ok, 2 no results, 1 other failure.

Engine notes (tried in order; first engine yielding enough saved images wins):
  baidu     - Baidu Images acjson JSON endpoint (cookie handshake first).
              Works without a key, hotlink-free CDN, best for CJK queries.
  ddg       - DuckDuckGo i.js JSON API (vqd token scraped from HTML).
              Rate-limits quickly (JS challenge when blocked), retries with backoff.
  auto      - tries engines in that order, stops once --count images saved.

All candidates pass a magic-byte + size check; garbage/HTML responses are
skipped. Images are for reference/inspection only, they do not grant
commercial licenses (mirror SKILL.md rule: 图源不是商用许可).

Known limits: unofficial APIs may break or rate-limit; images are for
reference/inspection only, they do not grant commercial licenses
(mirror SKILL.md rule: 图源不是商用许可).
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MIN_BYTES = 10_000
MAGIC = (b"\xff\xd8", b"\x89PNG", b"GIF8", b"RIFF")  # jpeg, png, gif, webp


def _get(url: str, referer: str | None = None, timeout: int = 15) -> bytes:
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def baidu_image_urls(query: str, count: int) -> list[tuple[str, str | None]]:
    """Baidu Images acjson results: (middleURL, thumbURL) pairs.

    Needs the BAIDUID cookie handshake (GET image.baidu.com first) and a
    search-page Referer, then returns hotlink-free img*.baidu.com CDN urls.
    Accepts CJK and latin queries alike.
    """
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.open(urllib.request.Request("https://image.baidu.com/",
                                       headers={"User-Agent": UA}), timeout=15).read(100)
    params = urllib.parse.urlencode({
        "word": query, "queryWord": query, "pn": 0, "rn": max(count * 3, 12),
        "tn": "resultjson_com", "ipn": "rj", "ct": 201326592, "fp": "result",
        "cl": 2, "lm": -1, "ie": "utf-8", "oe": "utf-8", "st": -1, "face": 0})
    req = urllib.request.Request(
        f"https://image.baidu.com/search/acjson?{params}",
        headers={"User-Agent": UA,
                 "Referer": "https://image.baidu.com/search/index?tn=baiduimage"})
    data = json.loads(opener.open(req, timeout=15).read().decode("utf-8", "ignore"))
    pairs = []
    for item in data.get("data", []):
        mid = item.get("middleURL") or item.get("hoverURL") or item.get("thumbURL")
        thumb = item.get("thumbURL") or mid
        if mid:
            pairs.append((mid, thumb))
        if len(pairs) >= count:
            break
    return pairs


def ddg_image_urls(query: str, count: int) -> list[tuple[str, str | None]]:
    """DuckDuckGo image results via scraped vqd token + i.js JSON endpoint.

    Retries with backoff: the vqd scrape and i.js rate-limit quickly but
    recover after a few seconds.
    """
    last = None
    for attempt in range(3):
        try:
            q = urllib.parse.quote(query)
            html = _get(f"https://duckduckgo.com/?q={q}&iax=images&ia=images").decode("utf-8", "ignore")
            m = (re.search(r"vqd=([\d-]+)&", html) or re.search(r"vqd='([\d-]+)'", html)
                 or re.search(r'vqd="([\d-]+)"', html))
            if not m:
                raise RuntimeError("vqd token not found (rate limited?)")
            params = urllib.parse.urlencode(
                {"l": "us-en", "o": "json", "q": query, "vqd": m.group(1), "f": ",,,", "p": "1"})
            data = json.loads(_get(f"https://duckduckgo.com/i.js?{params}",
                                   referer="https://duckduckgo.com/"))
            pairs = [(r["image"], None) for r in data.get("results", []) if r.get("image")]
            if pairs:
                return pairs[:count]
            raise RuntimeError("ddg: empty result set")
        except Exception as exc:
            last = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"ddg failed after retries: {last}")


def _relevance_sort(pairs: list[tuple[str, str | None]], query: str) -> list[tuple[str, str | None]]:
    """Rank candidates by keyword hits in the URL; detect polluted result pages.

    A polluted page (engine served trending content instead of the query)
    has almost no keyword matches, so the hit ratio doubles as a poison check.
    """
    words = [w.lower() for w in query.split() if len(w) > 2]
    if not words:
        return pairs

    def hits(pair):
        u = urllib.parse.unquote((pair[0] or "") + " " + (pair[1] or "")).lower()
        return sum(1 for w in words if w in u)

    ranked = sorted(pairs, key=hits, reverse=True)
    good = sum(1 for p in ranked if hits(p) > 0)
    if ranked and good / len(ranked) < 0.15 and len(ranked) >= 10:
        raise RuntimeError("result page looks polluted (no keyword matches; "
                           f"best hits {hits(ranked[0])}/{len(ranked)} candidates)")
    return ranked


def bing_image_urls(query: str, count: int) -> list[tuple[str, str | None]]:
    """Bing image results: (original murl, Bing CDN thumbnail turl) pairs.

    Unverified against stdlib TLS fingerprints (often polluted), so callers
    should treat this as the last-resort engine; turl ignores the target
    site's hotlink protection. Kept for --engine bing only.
    """
    params = urllib.parse.urlencode({"q": query, "form": "HDRSC2", "first": "1"})
    html = _get(f"https://www.bing.com/images/search?{params}").decode("utf-8", "ignore")
    out: list[tuple[str, str | None]] = []
    for blob in re.findall(r'class="iusc"[^>]*\sm="([^"]+)"', html):
        try:
            meta = json.loads(blob.replace("&quot;", '"'))
        except json.JSONDecodeError:
            continue
        pair = (meta.get("murl") or meta.get("turl"), meta.get("turl"))
        if pair[0]:
            out.append(pair)
        if len(out) >= count:
            break
    return _relevance_sort(out, query)


def download(url_pair: tuple[str, str | None], dest_dir: Path, index: int) -> Path | None:
    """Download one image; keep only real image files >= MIN_BYTES.

    For each URL tries twice (no Referer, then the engine Referer);
    on total failure of the original URL falls back to the Bing CDN
    thumbnail, which ignores hotlink protection.
    """
    primary, fallback = url_pair
    candidates = [u for u in (primary, fallback) if u]
    blob = None
    for url in candidates:
        for referer in (None, "https://www.bing.com/"):
            try:
                blob = _get(url, referer=referer, timeout=20)
            except Exception:
                continue
            if len(blob) >= MIN_BYTES and blob.startswith(MAGIC):
                break
            blob = None
        if blob is not None:
            break
    if blob is None:
        return None
    kind = ("png" if blob.startswith(b"\x89PNG") else
            "gif" if blob.startswith(b"GIF8") else
            "webp" if blob.startswith(b"RIFF") else "jpg")
    path = dest_dir / f"ref-{index:02d}.{kind}"
    path.write_bytes(blob)
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--query", required=True, help="search keywords")
    ap.add_argument("--count", type=int, default=5, help="how many images to keep")
    ap.add_argument("--out", required=True, help="output directory (created if missing)")
    ap.add_argument("--engine", choices=("auto", "baidu", "ddg", "bing"), default="auto")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):  # avoid GBK mojibake on Windows consoles
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    dest = Path(args.out)
    dest.mkdir(parents=True, exist_ok=True)

    engines = {"auto": (baidu_image_urls, ddg_image_urls),
               "baidu": (baidu_image_urls,), "ddg": (ddg_image_urls,),
               "bing": (bing_image_urls,)}
    pairs: list[tuple[str, str | None]] = []
    errors: list[str] = []
    need = args.count * 6  # over-fetch: many CDNs block hotlinking
    for engine in engines[args.engine]:
        try:
            # bing runs its own pollution check inside; other engines return
            # per-query API results (hash urls) where url-keyword checks would
            # misfire, so no global relevance sort here.
            pairs.extend(engine(args.query, need))
            if len(pairs) >= need:
                break
        except Exception as exc:
            errors.append(f"{engine.__name__}: {exc}")
    if not pairs:
        print(json.dumps({"status": "error", "engines": errors}, ensure_ascii=False),
              flush=True)
        return 2

    saved: list[str] = []
    for pair in pairs:
        if len(saved) >= args.count:
            break
        path = download(pair, dest, len(saved) + 1)
        if path:
            saved.append(path.name)
    if not saved:
        print(json.dumps({"status": "error", "reason": "downloads all failed",
                          "candidates": len(pairs)}, ensure_ascii=False), flush=True)
        return 2
    print(json.dumps({"status": "ok", "query": args.query, "saved": saved,
                      "dir": str(dest)}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
