#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["Pillow>=10.2", "numpy>=1.24", "imageio-ffmpeg>=0.5"]
# ///
"""Run with uv run --script tests/test_promo.py; generates all fixtures locally."""
import json
import shutil
import subprocess
import sys
import tempfile
import io
import unittest
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
import urllib.request
from pathlib import Path

from PIL import Image

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import promo
import commons


class DownloadContract(unittest.TestCase):
    """Exercise the real query parser and downloader without sending any requests."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.media = Path(temp.name) / 'media'
        self.jobs = [{'name': '01', 'title': 'File:十堰 站.JPG'},
                     {'name': '02', 'title': 'File:紫霄宮.jpg'}]
        self.pages, self.payloads = [], []
        for i, job in enumerate(self.jobs):
            buf = io.BytesIO()
            Image.new('RGB', (24, 16), ('red', 'blue')[i]).save(buf, 'JPEG')
            self.payloads.append(buf.getvalue())
            info = {'url': f'https://upload.wikimedia.org/{i}.jpg', 'width': 2200,
                    'thumburl': f'https://thumb.wikimedia.org/{i}.jpg?size=1920',
                    'size': len(self.payloads[-1]),
                    'descriptionurl': f'https://commons.wikimedia.org/wiki/File:{i}.jpg',
                    'extmetadata': {'Artist': {'value': f'Author {i}'},
                                    'LicenseShortName': {'value': 'CC BY 4.0'},
                                    'LicenseUrl': {'value': 'https://creativecommons.org/licenses/by/4.0/'}}}
            self.pages.append({'title': job['title'], 'imageinfo': [info]})

    @staticmethod
    def response(data, mime='image/jpeg'):
        stream = io.BytesIO(data)
        stream.headers = Message()
        stream.headers['Content-Type'] = mime
        stream.headers['Content-Length'] = str(len(data))
        return stream

    def test_batch_matches_titles_not_api_order_and_reuses_files(self):
        def serve(url):
            if url.startswith(commons.API):
                query = parse_qs(urlsplit(url).query)
                self.assertEqual(query['titles'], ['File:十堰 站.JPG|File:紫霄宮.jpg'])
                data = json.dumps({'query': {'pages': self.pages[::-1]}}).encode()
                return self.response(data, 'application/json')
            self.assertEqual(urlsplit(url).hostname, 'thumb.wikimedia.org')
            return self.response(self.payloads[int(urlsplit(url).path[1])])

        with patch.object(commons, 'open_url', side_effect=serve) as opening:
            first = commons.batch(self.media, self.jobs)
            self.assertEqual((first['reused'], opening.call_count), (0, 3))
            again = commons.batch(self.media, self.jobs)
            self.assertEqual((again['reused'], opening.call_count), (2, 4))
        for i, row in enumerate(first['files']):
            path = Path(row['file'])
            self.assertEqual(path.stem, self.jobs[i]['name'])
            self.assertEqual(path.read_bytes(), self.payloads[i])
            self.assertIn(f'Author {i}', path.with_name(path.name+'.credit.txt').read_text(encoding='utf-8'))

    def test_rate_limit_stops_batch_and_resume_skips_verified_media(self):
        jobs = self.jobs + [{'name': '03', 'title': 'File:Third.jpg'}]
        pages = self.pages + [{'title': jobs[2]['title'], 'imageinfo': self.pages[1]['imageinfo']}]
        limit = HTTPError('https://thumb.wikimedia.org/1.jpg', 429, 'limited', {'Retry-After': '90'}, None)
        with patch.object(commons, 'query', return_value=pages), patch.object(
                commons, 'open_url', side_effect=[self.response(self.payloads[0]), limit]) as opening:
            with self.assertRaisesRegex(ValueError, r'429.*Retry-After: 90.*1/3'):
                commons.batch(self.media, jobs)
            self.assertEqual(opening.call_count, 2)
        self.assertEqual(sorted(p.name for p in self.media.iterdir()), ['01.jpg', '01.jpg.credit.txt'])
        with patch.object(commons, 'query', return_value=self.pages), patch.object(
                commons, 'open_url', return_value=self.response(self.payloads[1])) as opening:
            self.assertEqual(commons.batch(self.media, self.jobs)['reused'], 1)
            opening.assert_called_once_with(self.pages[1]['imageinfo'][0]['thumburl'])

    def test_bad_thumbnail_fallback_and_unsafe_hosts(self):
        info = self.pages[0]['imageinfo'][0]
        missing = HTTPError(info['thumburl'], 404, 'missing', {}, None)
        with patch.object(commons, 'query', return_value=self.pages), patch.object(
                commons, 'open_url', side_effect=[missing, self.response(self.payloads[0])]) as opening:
            commons.batch(self.media, self.jobs[:1])
            self.assertEqual([c.args[0] for c in opening.call_args_list], [info['thumburl'], info['url']])
        for url in ('https://thumb.wikimedia.org.example.com/a.jpg', 'http://upload.wikimedia.org/a.jpg',
                    'https://upload.wikimedia.org@other.invalid/a.jpg'):
            with self.assertRaises(ValueError):
                commons.media_url(url)

    def test_collect_searches_once_and_reuses_the_search_metadata(self):
        pages = []
        for index, original in enumerate(self.pages):
            row = dict(original)
            row['index'] = index
            row['imageinfo'] = [dict(original['imageinfo'][0], width=1000, height=600)]
            pages.append(row)

        def serve(url):
            parsed = urlsplit(url)
            self.assertIn(parsed.hostname, {'upload.wikimedia.org', 'thumb.wikimedia.org'})
            i = int(parsed.path.split('/')[-1].split('.')[0])
            return self.response(self.payloads[i])

        with patch.object(commons, 'query', return_value=pages) as query, patch.object(
                commons, 'open_url', side_effect=serve) as opening:
            result = commons.collect(self.media, 'Demo place', count=2, mib=1)
            query.assert_called_once()
            self.assertEqual((result['search_requests'], result['download_count'], result['partial'], opening.call_count),
                             (1, 2, False, 2))
            again = commons.collect(self.media, 'Demo place', count=2, mib=1)
            self.assertEqual((again['download_count'], opening.call_count), (2, 2))
            self.assertEqual(query.call_count, 2)  # One fresh search per collect; zero per-file metadata calls.

    def test_cli_reports_failed_http_request_count_and_duration(self):
        failure = HTTPError(commons.API, 429, 'busy', {'Retry-After': '30'}, None)
        output = io.StringIO()
        args = ['commons.py', 'search', 'place']

        def request(url):
            commons.NETWORK_REQUESTS += 1
            raise failure

        with patch.object(commons, 'NETWORK_REQUESTS', 0), patch.object(
                commons, 'open_url', side_effect=request), patch.object(
                sys, 'argv', args), unittest.mock.patch('sys.stdout', output):
            result = commons.main()
        payload = json.loads(output.getvalue())
        self.assertEqual(result, 1)
        self.assertEqual(payload['network_requests'], 1)
        self.assertGreaterEqual(payload['elapsed_seconds'], 0)
        self.assertIn('429', payload['error'])

    def test_collect_uses_available_candidates_when_fewer_than_requested(self):
        row = dict(self.pages[0], index=0)
        row['imageinfo'] = [dict(row['imageinfo'][0], width=1000, height=600)]
        payload = self.payloads[0]
        response = self.response(payload)
        with patch.object(commons, 'query', return_value=[row]) as query, patch.object(
                commons, 'open_url', return_value=response) as opening:
            data = commons.collect(self.media, 'Demo', count=4, mib=1)
        query.assert_called_once()
        opening.assert_called_once()
        self.assertEqual((data['download_count'], data['requested_count'], data['partial']), (1, 4, True))
        self.assertEqual(Path(data['files'][0]['file']).read_bytes(), payload)

    def test_collect_accepts_large_original_with_small_thumbnail(self):
        row = dict(self.pages[0], index=0)
        row['imageinfo'] = [dict(row['imageinfo'][0], width=3200, height=1800, size=40*1048576)]
        payload = self.payloads[0]
        with patch.object(commons, 'query', return_value=[row]) as query, patch.object(
                commons, 'open_url', return_value=self.response(payload)) as opening:
            data = commons.collect(self.media, 'Demo', count=1, mib=1)
        query.assert_called_once()
        opening.assert_called_once_with(row['imageinfo'][0]['thumburl'])
        self.assertEqual((data['download_count'], data['partial']), (1, False))
        self.assertEqual(Path(data['files'][0]['file']).read_bytes(), payload)

    def test_redirects_and_failed_requests_are_included_in_metrics(self):
        with patch.object(commons, 'NETWORK_REQUESTS', 0):
            handler = commons.Redirect()
            redirected = handler.redirect_request(
                urllib.request.Request('https://commons.wikimedia.org/api'), None, 302, 'Found', {},
                'https://upload.wikimedia.org/file.jpg')
            self.assertIsNotNone(redirected)
            self.assertEqual(commons.NETWORK_REQUESTS, 1)
            failure = OSError('connection timeout')
            with patch.object(commons.urllib.request.OpenerDirector, 'open', side_effect=failure):
                with self.assertRaises(OSError):
                    commons.open_url('https://commons.wikimedia.org/w/api.php')
            self.assertEqual(commons.NETWORK_REQUESTS, 2)

    def test_batch_rejects_invalid_time_budget_before_network_access(self):
        with patch.object(commons, 'query') as query:
            for timeout in (0, 301, float('nan'), '5'):
                with self.assertRaises(ValueError):
                    commons.batch(self.media, self.jobs, timeout=timeout)
            query.assert_not_called()

    def test_html_and_corrupt_cache_are_never_reused(self):
        bad = b'<html>error</html>'*200
        with patch.object(commons, 'query', return_value=self.pages), patch.object(
                commons, 'open_url', return_value=self.response(bad)):
            with self.assertRaises(ValueError):
                commons.batch(self.media, self.jobs)
        self.assertEqual(list(self.media.iterdir()), [])
        (self.media/'01.jpg').write_bytes(bad)
        (self.media/'01.jpg.credit.txt').write_text(commons.credit(self.pages[0]), encoding='utf-8')
        with patch.object(commons, 'query', return_value=self.pages), patch.object(commons, 'open_url') as opening:
            with self.assertRaises(ValueError):
                commons.batch(self.media, self.jobs)
            opening.assert_not_called()
        self.assertEqual((self.media/'01.jpg').read_bytes(), bad)


class FrameContract(unittest.TestCase):
    def test_parallel_and_sequential_frames_are_identical(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp)/'photo.png'
            im = Image.linear_gradient('L').convert('RGB')
            im.save(source)
            size = (128, 72)
            black = Image.new('RGB', size)
            art = Image.new('RGBA', (128, 24), (240, 90, 10, 190))

            def collect(workers, motion):
                shot = {'region': [0, .25, 1, .75], 'motion': motion, 'focus': [.25, .2]}
                jobs = promo.frame_jobs(source, shot, size, 24, 0, 'realistic')
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    return list(promo.ordered_frames(pool, workers, jobs, art, black, 0, 24, 24))

            for motion in ('still', 'in', 'out'):
                serial = collect(1, motion)
                self.assertEqual(len(serial), 24)
                self.assertEqual(serial, collect(4, motion))
                self.assertEqual(serial[-1], black.tobytes())
                if motion == 'still':
                    self.assertEqual(serial[7], serial[9])
                else:
                    self.assertNotEqual(serial[7], serial[9])
            self.assertEqual(promo.photo_region(im, [.5, 0, 1, 1]).size, (128, 256))
            for region in ([1, 0, 0, 1], [-.1, 0, 1, 1], [0, 0, 0, 1], [0, 0, 1]):
                with self.assertRaises(ValueError):
                    promo.photo_region(im, region)


class Contract(unittest.TestCase):
    def test_timing(self):
        shots = [{'seconds': 1.25}, {}, {}, {}]
        counts = promo.allocate(shots, 12)
        self.assertEqual((len(counts), counts[0], sum(counts)), (4, 30, 288))
        self.assertGreaterEqual(min(counts), 12)
        for shots, total in [([], 8), ([{}]*7, 3), ([{'seconds': -1}], 3),
                             ([{'seconds': 4}, {}], 3), ([{'seconds': 1}], 3)]:
            with self.assertRaises(ValueError):
                promo.allocate(shots, total)

    def test_public_metadata(self):
        item = {'title': 'File:Temple.jpg', 'imageinfo': [{
            'url': 'https://upload.wikimedia.org/wikipedia/commons/a/ab/Temple.jpg',
            'descriptionurl': 'https://commons.wikimedia.org/wiki/File:Temple.jpg',
            'extmetadata': {'LicenseShortName': {'value': 'CC BY 4.0'},
                            'Artist': {'value': '<b>Lin &amp; Chen</b>'},
                            'LicenseUrl': {'value': 'https://creativecommons.org/licenses/by/4.0/'}}}]}
        result = commons.credit(item)
        self.assertIn('Lin & Chen', result)
        self.assertIn('CC BY 4.0', result)
        for bad in ('CC BY-ND 4.0', 'Unknown', 'CC BY-NC 3.0'):
            item['imageinfo'][0]['extmetadata']['LicenseShortName']['value'] = bad
            with self.assertRaises(ValueError):
                commons.credit(item)

    def cli(self, *args, success=True):
        p = subprocess.run(['uv', 'run', '--script', str(SCRIPTS / 'promo.py'), *map(str, args)],
                           capture_output=True, encoding='utf-8', errors='replace', timeout=60)
        self.assertEqual(p.returncode == 0, success, p.stderr[-500:] + p.stdout[-500:])
        return json.loads(p.stdout)

    def test_styles_affect_frames_and_preserve_timing(self):
        image = Image.linear_gradient('L').resize((192, 108)).convert('RGB')
        image.paste('#dc593b', (7, 13, 109, 53))
        original = image.tobytes()
        self.assertEqual(promo.stylize(image, 'realistic').tobytes(), original)
        looks = set()
        for style in promo.STYLES:
            result = promo.stylize(image, style)
            self.assertEqual((result.mode, result.size), ('RGB', image.size))
            looks.add(result.tobytes())
            counts = promo.allocate([{}, {'seconds': 1.25}, {}, {}], 12, style)
            self.assertEqual((sum(counts), counts[1]), (288, 30))
        self.assertGreaterEqual(len(looks), 6)
        self.assertEqual(len(looks), len(promo.STYLES))
        self.assertEqual(image.tobytes(), original)
        with self.assertRaises(ValueError):
            promo.allocate([{}], 1, 'unknown')

    def test_standalone_style_override(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            standalone = base / 'standalone'
            shutil.copytree(SCRIPTS, standalone, ignore=shutil.ignore_patterns('__pycache__'))
            media = base / 'media'
            media.mkdir()
            Image.new('RGB', (480, 270), '#5884bd').save(media / '01.png')
            project = base / 'cut'

            def run(*args, ok=True):
                p = subprocess.run(['uv', 'run', '--script', str(standalone / 'promo.py'), *map(str, args)],
                                   cwd=base, capture_output=True, encoding='utf-8', timeout=60)
                self.assertEqual(p.returncode == 0, ok, p.stderr[-500:]+p.stdout[-500:])
                return json.loads(p.stdout)

            run('plan', media, project, '--title', 'Demo', '--style', 'ink', '--seconds', 1, '--credit', 'Test')
            plan = project / 'plan.json'
            before = plan.read_bytes()
            self.assertEqual(json.loads(before)['style'], 'ink')
            for key, opts in [('ink', []), ('neon', ['--style', 'neon'])]:
                result = run('render', project, '--draft', *opts)['data']
                report = json.loads((Path(result['output'])/'check.json').read_bytes())
                self.assertEqual((report['style'], report['frames'], report['full_decode']), (key, 24, True))
            self.assertEqual(plan.read_bytes(), before)
            legacy = json.loads(before)
            del legacy['style']
            plan.write_text(json.dumps(legacy), encoding='utf-8')
            result = run('render', project, '--draft')['data']
            self.assertEqual(result['style'], 'realistic')
            legacy['style'] = 'unknown'
            plan.write_text(json.dumps(legacy), encoding='utf-8')
            self.assertIn('style', run('render', project, '--draft', ok=False)['error'].lower())

    def test_real_movie(self):
        with tempfile.TemporaryDirectory() as base:
            root = Path(base); media = root / '样片 sources'; media.mkdir()
            project = root / 'cut'
            self.cli('plan', media, project, '--title', 'Test', success=False)
            Image.new('RGB', (680, 445), '#c28452').save(media / '01.jpg')
            subprocess.run([promo.ffmpeg(), '-v', 'error', '-f', 'lavfi', '-i',
                            'testsrc2=size=400x288:rate=25:duration=2.5', '-c:v', 'libx264',
                            str(media / '02.mp4')], check=True, timeout=20)
            self.cli('plan', media, project, '--title', 'Test', '--seconds', 3, '--portrait')
            plan = project / 'plan.json'
            edit = json.loads(plan.read_text(encoding='utf-8'))
            self.assertEqual([s['file'] for s in edit['shots']], ['01.jpg', '02.mp4'])
            edit['shots'][0].update(seconds=1.5, credit='Photo by Q.')
            edit['shots'][1].update(start=0.3, caption='Market', credit='Film by V.')
            plan.write_text(json.dumps(edit), encoding='utf-8')
            self.cli('render', project, '--draft')
            out = project / 'draft'
            for name in ('film.mp4', 'cover.jpg', 'preview.jpg', 'credits.txt', 'check.json'):
                self.assertGreater((out / name).stat().st_size, 30)
            with Image.open(out / 'cover.jpg') as im:
                self.assertEqual(im.size, (360, 640))
            report = json.loads((out / 'check.json').read_text(encoding='utf8'))
            self.assertEqual(report['frames'], 72)
            self.assertIn('Film by V.', (out / 'credits.txt').read_text(encoding='utf8'))
            for filename, start in [('02.mp4', 2.2), ('02.mp4', -1), ('../escape.jpg', 0)]:
                edit['shots'][1].update(file=filename, start=start)
                plan.write_text(json.dumps(edit), encoding='utf-8')
                self.cli('render', project, '--draft', success=False)
            self.assertFalse((project / 'draft-02' / 'film.mp4').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
