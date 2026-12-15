#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["Pillow>=10.2", "imageio-ffmpeg>=0.5"]
# ///
"""Find and validate public Wikimedia Commons media.
uv run --script commons.py search "Xi'an" --video
uv run --script commons.py get media "File:Example.jpg" --name 01
uv run --script commons.py batch media selection.json
The UTF-8 selection is a list of {"name":"01", "title":"File:Example.jpg"}.
Only titles and public search terms are sent. Never upload local files.
"""
import argparse
import html
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = 'https://commons.wikimedia.org/w/api.php?'
AGENT = 'VideoGenerator/2.0 (https://github.com/AI-Redfish/skill; public media lookup)'
PHOTOS = {'.jpg': 'JPEG', '.jpeg': 'JPEG', '.png': 'PNG', '.webp': 'WEBP'}
VIDEOS = {'.webm', '.ogv', '.mp4'}
EXT = PHOTOS.keys() | VIDEOS
CDNS = {'upload.wikimedia.org', 'thumb.wikimedia.org'}
ERRORS = (ValueError, TypeError, KeyError, IndexError, OSError, http.client.HTTPException, subprocess.SubprocessError)
NETWORK_REQUESTS = 0
NETWORK_DEADLINE = None


def checked(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != 'https' or parts.netloc not in CDNS | {'commons.wikimedia.org'}:
        raise ValueError('Only HTTPS Commons or Wikimedia media links are supported')
    return url


def media_url(url):
    url = checked('https:' + url if url.startswith('//') else url)
    if urllib.parse.urlsplit(url).netloc not in CDNS:
        raise ValueError('Unexpected media host')
    return url


def remaining_time():
    if NETWORK_DEADLINE is None:
        return None
    remaining = NETWORK_DEADLINE-time.monotonic()
    if remaining <= 0:
        raise TimeoutError('Batch network deadline exceeded')
    return remaining


def limit_response_read(response):
    remaining = remaining_time()
    if remaining is None:
        return
    raw = getattr(getattr(response, 'fp', None), 'raw', None)
    sock = getattr(raw, '_sock', None)
    if sock is not None:
        sock.settimeout(remaining)


class Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if NETWORK_DEADLINE is not None and time.monotonic() >= NETWORK_DEADLINE:
            raise TimeoutError('Batch network deadline exceeded')
        global NETWORK_REQUESTS
        NETWORK_REQUESTS += 1
        return super().redirect_request(req, fp, code, msg, headers, checked(newurl))


def open_url(url):
    global NETWORK_REQUESTS
    url = checked(url)
    req = urllib.request.Request(url, headers={'User-Agent': AGENT})
    host = urllib.parse.urlsplit(url).hostname
    timeout = 8 if host == 'commons.wikimedia.org' else 25
    if NETWORK_DEADLINE is not None:
        timeout = min(timeout, remaining_time())
    response = urllib.request.build_opener(Redirect()).open(req, timeout=timeout)
    NETWORK_REQUESTS += 1
    return response


def query(**opts):
    params = dict(action='query', format='json', formatversion=2, prop='imageinfo',
                  iiprop='url|size|extmetadata',
                  iiextmetadatafilter='Artist|Attribution|LicenseShortName|LicenseUrl|Credit')
    params.update(opts)
    with open_url(API + urllib.parse.urlencode(params)) as response:
        limit_response_read(response)
        result = json.load(response)
    if 'error' in result:
        raise ValueError(result['error'].get('info', 'Commons query failed'))
    return result.get('query', {}).get('pages', [])


def clean(text):
    return ' '.join(html.unescape(re.sub(r'<[^>]*>', ' ', text)).split())


def credit(item):
    info = item['imageinfo'][0]
    values = {key: clean(field.get('value', '')) for key, field in info['extmetadata'].items()}
    license_name = values.get('LicenseShortName', '')
    if not re.fullmatch(r'CC BY(?:-SA)? [1-4]\.\d|CC0(?: 1\.0)?|Public domain', license_name, re.I):
        raise ValueError(f'License needs manual review: {license_name or "missing"}')
    owner = values.get('Attribution') or values.get('Artist')
    if not owner:
        raise ValueError('Author or attribution missing')
    terms = values.get('LicenseUrl', '')
    if license_name.upper().startswith('CC BY') and not terms:
        raise ValueError('License URL missing')
    return ' | '.join(x for x in [item['title'], owner, info['descriptionurl'], license_name, terms] if x)


def search(term, video, limit):
    kind = 'video' if video else 'bitmap'
    rows = query(generator='search', gsrnamespace=6, gsrlimit=limit,
                 gsrsearch=f'{term} filetype:{kind}')
    found = []
    for row in sorted(rows, key=lambda r: r.get('index', 0)):
        try:
            line = credit(row)
            info = row['imageinfo'][0]
            if Path(row['title']).suffix.lower() not in EXT:
                continue
            found.append({'title': row['title'], 'size': [info.get('width'), info.get('height')],
                          'MiB': round(info.get('size', 0) / 1048576, 1), 'credit': line})
        except (ValueError, IndexError, KeyError):
            continue
    return {'candidates': found, 'skipped': len(rows) - len(found)}


def original(item, limit):
    info = item['imageinfo'][0]
    ext = Path(item['title']).suffix.lower()
    if ext not in EXT or info.get('size', 0) > limit:
        raise ValueError('Unsupported original or over the download limit')
    return media_url(info['url']), ext


def choose(item, limit):
    info = item['imageinfo'][0]
    ext = Path(item['title']).suffix.lower()
    if ext in VIDEOS:
        derivatives = (item.get('videoinfo') or [{}])[0].get('derivatives', [])
        for size in (720, 1080, 480):
            for row in derivatives:
                url = row.get('src', '')
                path = urllib.parse.urlsplit(url).path.lower()
                if f'.{size}p.' in path and path.endswith('.webm'):
                    return media_url(url), '.webm'
    elif ext in PHOTOS and info.get('thumburl') and info.get('width', 0) > 1920:
        url = info['thumburl']
        suffix = Path(urllib.parse.urlsplit(url).path).suffix.lower()
        if suffix in PHOTOS:
            return media_url(url), suffix
    return original(item, limit)


def validate(path, ext, cap, expected=0):
    size = path.stat().st_size
    if not 0 < size <= cap or (expected and size != expected):
        raise ValueError('Empty, incomplete or oversized file')
    if ext in PHOTOS:
        from PIL import Image
        try:
            with Image.open(path) as im:
                if im.format != PHOTOS[ext] or im.width*im.height > 60_000_000:
                    raise ValueError('Wrong image type or over 60 megapixels')
                im.load()
        except (Image.DecompressionBombError, OSError, SyntaxError) as exc:
            raise ValueError('Invalid or truncated image') from exc
    else:
        with path.open('rb') as stream:
            head = stream.read(12)
        if not {'.mp4': head[4:8] == b'ftyp', '.webm': head.startswith(b'\x1aE\xdf\xa3'),
                '.ogv': head.startswith(b'OggS')}.get(ext):
            raise ValueError('Wrong video container')
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        check = subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-xerror', '-protocol_whitelist', 'file,pipe',
                                '-i', str(path), '-map', '0:v:0', '-frames:v', '1', '-vf', 'scale=2:2',
                                '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1'], capture_output=True, timeout=25)
        if check.returncode or len(check.stdout) != 12:
            raise ValueError('Cannot decode first video frame')
    return size


def download(url, tmp, ext, cap, original_size):
    with open_url(media_url(url)) as response, tmp.open('wb') as stream:
        length = int(response.headers.get('Content-Length', 0))
        kind = response.headers.get_content_maintype()
        if length > cap or kind not in ('image', 'video', 'application'):
            raise ValueError('Over limit or not a media response')
        while True:
            limit_response_read(response)
            block = response.read(256 * 1024)
            if not block:
                break
            if stream.tell() + len(block) > cap:
                raise ValueError('Download over limit')
            stream.write(block)
        if length and stream.tell() != length:
            raise ValueError('Incomplete download')
    return validate(tmp, ext, cap, original_size)


def publish(tmp, target):
    # Same volume. Linking a finished file never replaces a user's existing file.
    try:
        os.link(tmp, target)
    except FileExistsError:
        raise
    except OSError:
        with target.open('xb') as stream:
            try:
                with tmp.open('rb') as src:
                    shutil.copyfileobj(src, stream)
                stream.flush()
            except BaseException:
                stream.close()
                target.unlink(missing_ok=True)
                raise


def save(folder, name, item, cap, resume):
    line = credit(item)
    info = item['imageinfo'][0]
    url, ext = choose(item, cap)
    folder.mkdir(exist_ok=True, parents=True)
    # Match both the actual media and the full, freshly queried attribution before reusing.
    for suffix in EXT:
        path = folder / (name + suffix)
        note = path.with_name(path.name + '.credit.txt')
        if path.is_symlink() or note.is_symlink():
            raise ValueError('Refusing a symlink in the media folder')
        if path.exists() or note.exists():
            if (not resume or not path.is_file() or not note.is_file() or
                    suffix not in (ext, Path(item['title']).suffix.lower()) or
                    note.read_text(encoding='utf-8-sig').strip() != line):
                raise FileExistsError(f'Name in use or credit mismatch: {name}')
            size = validate(path, suffix, cap)
            return {'file': str(path.resolve()), 'credit': line, 'bytes': size, 'reused': True}
    with tempfile.TemporaryDirectory(dir=folder, prefix='.download-') as d:
        tmp = Path(d)/'media.part'
        try:
            size = download(url, tmp, ext, cap, info.get('size', 0) if url == info['url'] else 0)
        except urllib.error.HTTPError as exc:
            # Never use a fallback for throttling, access denial or a failing service.
            if exc.code not in (404, 410) or url == info['url']:
                raise
            exc.close()  # Release the failed derivative response before fetching the original.
            url, ext = original(item, cap)
            size = download(url, tmp, ext, cap, info.get('size', 0))
        target = folder / (name + ext)
        side = target.with_name(target.name + '.credit.txt')
        note = Path(d)/'credit.txt'
        note.write_text(line+'\n', encoding='utf-8')
        publish(note, side)
        try:
            publish(tmp, target)
        except BaseException:
            side.unlink(missing_ok=True)
            raise
    return {'file': str(target.resolve()), 'credit': line, 'bytes': size, 'reused': False}


def title_key(title):
    if not isinstance(title, str) or not title.startswith('File:') or '|' in title or len(title) > 300:
        raise ValueError('Use one exact File: title per selection')
    name = ' '.join(unicodedata.normalize('NFC', title[5:]).replace('_', ' ').split())
    if Path(name).suffix.lower() not in EXT:
        raise ValueError('Unsupported media type')
    return name[:1].upper() + name[1:]


def describe_error(exc):
    if isinstance(exc, urllib.error.HTTPError):
        exc.close()
        if exc.code == 429:
            delay = (exc.headers or {}).get('Retry-After')
            return 'Commons HTTP 429: stop and use local material.' + (f' Retry-After: {delay}' if delay else '')
    return str(exc)


def batch(folder, jobs, mib=256, *, resume=True, timeout=90):
    if (not isinstance(jobs, list) or not 1 <= len(jobs) <= 20 or
            type(timeout) not in (int, float) or not 1 <= timeout <= 300 or mib < 1):
        raise ValueError('Supply 1–20 selections, a positive --max-mib and --timeout 1–300 seconds')
    names, selected = set(), {}
    for job in jobs:
        if not isinstance(job, dict):
            raise ValueError('Each selection needs a name and a title')
        name = job['name']
        key = title_key(job['title'])
        if not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,58}', name):
            raise ValueError('Use a short alphanumeric name such as 01-wall')
        if name.casefold() in names or key in selected:
            raise ValueError('Use unique names and titles in one batch')
        names.add(name.casefold())
        selected[key] = name
    global NETWORK_DEADLINE
    previous_deadline = NETWORK_DEADLINE
    NETWORK_DEADLINE = time.monotonic() + timeout
    try:
        opts = {'titles': '|'.join(job['title'] for job in jobs), 'iiurlwidth': 1920}
        if any(Path(key).suffix.lower() in VIDEOS for key in selected):
            opts.update(prop='imageinfo|videoinfo', viprop='derivatives')
        rows = {title_key(row['title']): row for row in query(**opts) if row.get('imageinfo')}
        files = []
        for key, name in selected.items():
            try:
                if key not in rows:
                    raise ValueError('File not found or missing metadata')
                files.append(save(folder, name, rows[key], mib*1048576, resume))
            except ERRORS as exc:
                raise ValueError(f'{name}: {describe_error(exc)} Completed {len(files)}/{len(jobs)}; '
                                 'verified downloads retained.') from exc
        return {'files': files, 'reused': sum(f['reused'] for f in files)}
    finally:
        NETWORK_DEADLINE = previous_deadline


def collect(folder, term, count=4, mib=24, timeout=90):
    """Search once, then download a short, licensed set without a second metadata call."""
    global NETWORK_DEADLINE
    if (not isinstance(term, str) or not term.strip() or len(term) > 240 or
            type(count) is not int or not 1 <= count <= 8 or type(mib) is not int or mib < 1 or
            type(timeout) not in (int, float) or not 1 <= timeout <= 300):
        raise ValueError('Provide a query, --count 1–8, --max-mib and --timeout 1–300 seconds')
    folder = Path(folder)
    folder.mkdir(exist_ok=True, parents=True)
    previous_deadline = NETWORK_DEADLINE
    NETWORK_DEADLINE = time.monotonic() + timeout
    selected = []
    try:
        rows = query(generator='search', gsrnamespace=6, gsrlimit=20,
                     gsrsearch=f'{term.strip()} filetype:bitmap')
        for row in sorted(rows, key=lambda item: item.get('index', 0)):
            try:
                info = row['imageinfo'][0]
                w, h = info.get('width', 0), info.get('height', 0)
                if (Path(row['title']).suffix.lower() not in PHOTOS or not .72 <= w/h <= 2.6 or
                        w*h < 500_000 or w*h > 60_000_000):
                    continue
                credit(row)
                choose(row, mib*1048576)
                selected.append(row)
                if len(selected) == count:
                    break
            except (ValueError, KeyError, IndexError, ZeroDivisionError):
                continue
        if not selected:
            raise ValueError(f'No suitable, attributable photos found for: {term.strip()}')
        files = []
        for _, job in enumerate(selected):
            if NETWORK_DEADLINE is not None and time.monotonic() >= NETWORK_DEADLINE:
                raise TimeoutError(f'Batch deadline exceeded; downloaded {len(files)}/{count}. '
                                   'Stop requests and use verified files.')
            name = f'{len(files)+1:02d}'
            try:
                files.append(save(folder, name, job, mib*1048576, resume=True))
            except ERRORS as exc:
                raise ValueError(f'{name}: {describe_error(exc)}; downloaded {len(files)}/{count}. '
                                 'Stop all network requests and use verified files.') from exc
        return {'files': files, 'selected': [item['title'] for item in selected],
                'search_requests': 1, 'download_count': len(files), 'requested_count': count,
                'partial': len(files) < count}
    finally:
        NETWORK_DEADLINE = previous_deadline


def fetch(folder, title, name, mib):
    return batch(folder, [{'name': name, 'title': title}], mib, resume=False)['files'][0]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='mode', required=True)
    s = sub.add_parser('search')
    s.add_argument('term')
    s.add_argument('--video', action='store_true')
    s.add_argument('--limit', type=int, choices=range(1, 26), default=20)
    g = sub.add_parser('get')
    g.add_argument('folder', type=Path)
    g.add_argument('title')
    g.add_argument('--name', required=True)
    g.add_argument('--max-mib', type=int, default=256)
    b = sub.add_parser('batch', help='One metadata query; fetch in order and reuse validated downloads')
    b.add_argument('folder', type=Path)
    b.add_argument('selection', type=Path, help='UTF-8 JSON list of 1–20 name/title objects')
    b.add_argument('--max-mib', type=int, default=256)
    b.add_argument('--timeout', type=float, default=90,
                   help='total seconds for the batch, 1–300 (default: 90)')
    c = sub.add_parser('collect', help='Search once and fetch a short licensed photo set')
    c.add_argument('folder', type=Path)
    c.add_argument('term', help='One short query combining the subject and place')
    c.add_argument('--count', type=int, default=4, choices=range(1, 9))
    c.add_argument('--max-mib', type=int, default=24)
    c.add_argument('--timeout', type=float, default=90, help='Total seconds for search and downloads')
    a = p.parse_args()
    started = time.perf_counter()
    requests_before = NETWORK_REQUESTS
    try:
        if a.mode == 'search':
            data = search(a.term, a.video, a.limit)
        elif a.mode == 'batch':
            jobs = json.loads(a.selection.read_text(encoding='utf-8-sig'))
            data = batch(a.folder, jobs, a.max_mib, timeout=a.timeout)
        elif a.mode == 'collect':
            data = collect(a.folder, a.term, a.count, a.max_mib, a.timeout)
        else:
            data = fetch(a.folder, a.title, a.name, a.max_mib)
        data.update(elapsed_seconds=round(time.perf_counter()-started,
                                          3), network_requests=NETWORK_REQUESTS-requests_before)
        print(json.dumps({'status': 'ok', 'data': data}, ensure_ascii=False))
    except ERRORS as exc:
        elapsed = round(time.perf_counter()-started, 3)
        print(json.dumps({'status': 'error', 'error': describe_error(exc),
                          'elapsed_seconds': elapsed,
                          'network_requests': NETWORK_REQUESTS-requests_before}, ensure_ascii=False))
        return 1
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
