#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["Pillow>=10.2", "numpy>=1.24", "imageio-ffmpeg>=0.5"]
# ///
"""Standalone multi-style editor. Python 3.10+, Pillow, NumPy; FFmpeg on PATH or imageio-ffmpeg.
uv run --script promo.py doctor
uv run --script promo.py styles [--image MEDIA/01.jpg --output looks.jpg]
uv run --script promo.py plan MEDIA PROJECT --title '西安' --seconds 30 --style ink
uv run --script promo.py scan MEDIA/02.webm PROJECT/look.jpg --start 45 --span 10 --step .5
uv run --script promo.py render PROJECT [--style comic] [--draft] [--font PATH] [--workers N]
No network calls, no source mutations. The plan is data, never a shell or filter program.
"""
import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tempfile
import time
import wave
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache, partial

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

FPS = 24
SR = 48000
DEFAULT_STYLE = 'realistic'
PHOTOS = {'.jpg', '.jpeg', '.png', '.webp'}
VIDEOS = {'.mp4', '.m4v', '.mov', '.webm', '.ogv', '.mkv'}
AUDIO = {'.mp3', '.aac', '.m4a', '.wav', '.ogg', '.flac'}
RES = Image.Resampling


@dataclass(frozen=True)
class Style:
    label: str
    beat: int  # whole frames, shared by the score and edit grid
    zoom: float
    title: str
    accent: str
    transpose: int
    drum: float

    @property
    def bpm(self):
        return 60 * FPS // self.beat


STYLES = {
    'realistic': Style('写实', 15, .078, '#fff9e9', '#ffdda1', 0, .27),
    'cinematic': Style('电影', 18, .055, '#fff8e9', '#e5bd80', -5, .35),
    'ink': Style('国风水墨', 20, .038, '#fffaf0', '#ff997f', 0, .07),
    'vintage': Style('复古胶片', 16, .067, '#fff1c4', '#f4bf87', -2, .20),
    'neon': Style('赛博霓虹', 12, .120, '#a6ffff', '#ff8ad8', -3, .38),
    'comic': Style('彩色漫画', 12, .140, '#ffea5c', '#ffffff', 5, .31),
    'pastel': Style('清新柔彩', 16, .045, '#fff8ff', '#baf6ee', 3, .12),
    'noir': Style('黑白光影', 18, .050, '#ffffff', '#d0d0d0', -7, .18),
}


def preset(style):
    if not isinstance(style, str) or style not in STYLES:
        raise ValueError('Unknown style. Choose: ' + ', '.join(STYLES))
    return STYLES[style]


@lru_cache(maxsize=len(STYLES))
def color_lut(style):
    """Build one RGB lookup table per palette, not one Python loop per pixel."""
    def grade(r, g, b):
        y = .213*r + .715*g + .072*b
        if style == 'cinematic':
            base = .5 + 1.12*(y-.5)
            rgb = (base+.89*(r-y)+.10*y-.06, base+.88*(g-y)+.03, base+.84*(b-y)+.11-.18*y)
        elif style == 'vintage':
            base = .10 + .80*y
            rgb = (base+.73*(r-y)+.065, base+.68*(g-y)+.018, base+.53*(b-y)-.064*y)
        elif style == 'neon':
            pink = max(0, r-g)
            blue = max(0, b-r)
            rgb = (1.18*r-.10+.25*pink+.085*(1-y), 1.10*g-.09+.40*blue,
                   .14+1.08*b+.56*pink+.12*y)
        elif style == 'pastel':
            base = .13 + .87*y**.88
            rgb = (base+.71*(r-y)+.02, base+.72*(g-y), base+.76*(b-y)+.026)
        elif style == 'noir':
            rgb = (y + .92*(y-.5)*y*(1-y),)*3
        else:
            rgb = (y+1.32*(r-y), y+1.32*(g-y), y+1.32*(b-y))
        return tuple(max(0., min(1., c)) for c in rgb)
    return ImageFilter.Color3DLUT.generate(17, grade)


def stylize(image, style):
    """Apply the same frame treatment to artwork, photographs and video before text."""
    preset(style)
    if style == DEFAULT_STYLE:
        return image
    if style not in ('ink', 'comic'):
        return image.filter(color_lut(style))
    scale = max(.6, min(image.size)/540)
    smooth = image.filter(ImageFilter.GaussianBlur(.65*scale))
    gray = smooth.convert('L')
    # Only darken the shadow side of contours. Fixed thresholds avoid flicker across frames.
    edges = ImageChops.subtract(gray.filter(ImageFilter.GaussianBlur(2.6*scale)), gray)
    if style == 'ink':
        wash = gray.point(lambda v: round(255*(v/255)**.83))
        wash = ImageChops.subtract(wash, edges.point(lambda v: min(146, 4*v)))
        return ImageOps.colorize(wash, '#102425', '#fff9e6', mid='#83948c', midpoint=136)
    base = smooth.filter(color_lut(style)).point([min(255, 16+32*(v//32)) for v in range(256)]*3)
    lines = edges.point(lambda v: max(0, min(255, (v-7)*16)))
    return Image.composite(Image.new('RGB', image.size, '#15182b'), base, lines)


def styles(a):
    data = {key: {'name': s.label, 'bpm': s.bpm, 'frames_per_beat': s.beat} for key, s in STYLES.items()}
    if bool(a.image) != bool(a.output):
        raise ValueError('Use --image and --output together')
    if a.image:
        if a.output.suffix.lower() not in ('.jpg', '.jpeg'):
            raise ValueError('Choose a new JPG for the comparison sheet')
        im = ImageOps.contain(still(a.image), (640, 360), RES.LANCZOS)
        a.output.parent.mkdir(parents=True, exist_ok=True)
        sheet([(stylize(im, key), f'{key}   {s.bpm} BPM') for key, s in STYLES.items()], a.output)
    return {'styles': data, 'sheet': str(a.output.resolve()) if a.output else None}


@lru_cache(None)
def ffmpeg():
    found = shutil.which('ffmpeg')
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError) as exc:
        raise ValueError('Check FFmpeg or run uv run --script promo.py doctor to verify the managed environment') from exc


def cmd():
    return [ffmpeg(), '-hide_banner', '-nostdin', '-loglevel', 'error']


def local(path):
    return ['-protocol_whitelist', 'file,pipe', '-i', str(path)]


def checked(args, timeout=90):
    p = sp.run(args, stdout=sp.PIPE, stderr=sp.PIPE, timeout=timeout)
    if p.returncode:
        raise ValueError(p.stderr.decode('utf-8', 'replace')[-750:] or 'FFmpeg failed')
    return p


def num(x, lo, hi, key):
    if type(x) not in (int, float) or not lo <= x <= hi:
        raise ValueError(f'{key} must be a number between {lo} and {hi}')
    return x


def text(x, name, size=80):
    if not isinstance(x, str) or len(x) > size or any(ord(ch) < 32 for ch in x):
        raise ValueError(f'{name}: expected a single line of at most {size} characters')
    return x.strip()


def allocate(shots, seconds, style=DEFAULT_STYLE):
    """Lock explicit durations first, then place free cuts on the nearest usable beat."""
    beat = preset(style).beat
    n = round(FPS * num(seconds, 1, 120, 'seconds'))
    if not isinstance(shots, list) or not 1 <= len(shots) <= 60:
        raise ValueError('Use 1–60 shots')
    counts, free = [], []
    for i, shot in enumerate(shots):
        if not isinstance(shot, dict):
            raise ValueError(f'Shot {i+1} must be an object')
        if shot.get('seconds') is None:
            counts.append(0)
            free.append(i)
        else:
            counts.append(round(FPS * num(shot['seconds'], .5, 120, f'shot {i+1} seconds')))
    spare = n - sum(counts)
    if spare < len(free) * 12 or (not free and spare != 0):
        raise ValueError('Clip lengths do not fit. Allow at least 0.5 s per shot; omit seconds on one or more shots to auto-fit.')
    pos = 0
    left = len(free)
    for i, count in enumerate(counts):
        if not count:
            cut = round((pos + spare / left) / beat) * beat
            count = spare if left == 1 else min(spare - 12*(left-1), max(12, cut - pos))
            counts[i] = count
            spare -= count
            left -= 1
        pos += count
    return counts


def source(media, name, extensions):
    if not isinstance(name, str) or not name or any(x in name for x in ('/', '\\', ':', '\x00')):
        raise ValueError('Use a plain filename inside the selected media directory')
    p = (media / name).resolve()
    if p.parent != media or not p.is_file() or p.suffix.lower() not in extensions:
        raise ValueError(f'Missing, outside media directory or unsupported: {name}')
    return p


def font_file(custom=None):
    paths = [custom] if custom else [
        'C:/Windows/Fonts/NotoSerifSC-VF.ttf', 'C:/Windows/Fonts/msyh.ttc',
        'C:/Windows/Fonts/simsun.ttc', '/System/Library/Fonts/PingFang.ttc',
        '/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc',
        '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
        '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
        '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf']
    path = next((Path(p) for p in paths if Path(p).is_file()), None)
    if path is None:
        raise ValueError('No suitable font file found. Provide --font PATH to a local TTF, TTC or OTF.')
    return str(path.resolve())


@lru_cache(96)
def font(path, size):
    face = ImageFont.truetype(path, size, index=2 if 'CJK-' in path and path.endswith('.ttc') else 0)
    if path.endswith('-VF.ttf'):
        try:
            face.set_variation_by_axes([600])
        except (AttributeError, OSError, ValueError):
            pass
    return face


def doctor(args):
    encoders = checked(cmd() + ['-encoders']).stdout.decode(errors='replace')
    if any(x not in encoders for x in ('libx264 ', ' aac ')):
        raise ValueError('FFmpeg must provide libx264 and aac')
    path = font_file(args.font)
    f = font(path, 40)
    return {'ffmpeg': ffmpeg(), 'font': path, 'chinese': bytes(f.getmask('安')) != bytes(f.getmask('\uffff')),
            'python': sys.version.split()[0], 'fps': FPS, 'bpm': preset(DEFAULT_STYLE).bpm,
            'styles': list(STYLES)}


def still(path):
    with Image.open(path) as im:
        if im.width * im.height > 60000000:
            raise ValueError(f'Resize photo to under 60 megapixels: {path.name}')
        return ImageOps.exif_transpose(im).convert('RGB')


def raw_images(args, w, h, limit):
    """Read complete frames only. A truncated clip must never become a freeze-frame."""
    argv = cmd() + args + ['-an', '-sn', '-frames:v', str(limit), '-pix_fmt', 'rgb24', '-threads', '2', '-f', 'rawvideo', 'pipe:1']
    with tempfile.TemporaryFile() as log, sp.Popen(argv, stdout=sp.PIPE, stderr=log) as p:
        try:
            for _ in range(limit):
                data = p.stdout.read(w*h*3)
                if not data:
                    break
                if len(data) != w*h*3:
                    raise ValueError('Incomplete video frame')
                yield Image.frombytes('RGB', (w, h), data)
            if p.wait(timeout=25):
                log.seek(0)
                raise ValueError(log.read().decode('utf-8', 'replace')[-600:] or 'Video decode failed')
        finally:
            if p.poll() is None:
                p.kill()
            p.stdout.close()


def sheet(images, path):
    if not images:
        raise ValueError('No frames decoded; check the source and start time')
    cols = min(4, len(images))
    result = Image.new('RGB', (cols*324, math.ceil(len(images)/cols)*210), '#12191e')
    draw = ImageDraw.Draw(result)
    label = ImageFont.load_default(size=16)
    for j, (im, tag) in enumerate(images):
        im = ImageOps.contain(im, (320, 180), RES.LANCZOS)
        x, y = j % cols * 324, j // cols * 210
        result.paste(im, (x+(320-im.width)//2, y+(180-im.height)//2))
        draw.text((x+6, y+183), tag, fill='#ffe0a1', font=label)
    with path.open('xb') as f:
        result.save(f, format='JPEG', quality=91)


def scaled(w, h):
    return f'scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1'


def scan(a):
    src = a.video.resolve()
    source(src.parent, src.name, VIDEOS)
    start = num(a.start, 0, 86400, 'start')
    span = num(a.span, .25, 120, 'span')
    stride = max(1, round(num(a.step, 1/FPS, 120, 'step')*FPS))
    length = round(span*FPS)
    if math.ceil(length/stride) > 72:
        raise ValueError('Over 72 thumbnails. Increase --step or shorten --span.')
    if a.output.suffix.lower() not in ('.jpg', '.jpeg'):
        raise ValueError('Use a new .jpg for the contact sheet')
    samples, peaks, prev = [], [], None
    vf = f'fps={FPS}:start_time=0,' + scaled(288, 162)
    args = ['-threads', '3', '-ss', str(start)] + local(src) + ['-vf', vf]
    for i, im in enumerate(raw_images(args, 288, 162, length)):
        point = start+i/FPS
        if i % stride == 0:
            samples.append((im, f'{point:.3f} s'))
        frame = np.asarray(im, dtype=np.int16)[::4, ::4]
        if prev is not None and np.abs(frame-prev).mean() > 32 and (not peaks or point-peaks[-1] > .20):
            peaks.append(round(point, 3))
        prev = frame
    a.output.parent.mkdir(parents=True, exist_ok=True)
    sheet(samples, a.output)
    return {'sheet': str(a.output.resolve()), 'samples': len(samples), 'possible_cuts_seconds': peaks,
            'last_decoded_seconds': round(point, 3)}


def write_json(path, obj):
    with path.open('x', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write('\n')


def create_plan(a):
    media, project = a.media.resolve(), a.project.resolve()
    if not media.is_dir() or media == project:
        raise ValueError('Use an existing media folder and a separate project folder')
    if (project/'plan.json').exists() or (project/'sources.jpg').exists():
        raise ValueError('Project already exists. Edit its plan.json or use a new directory.')
    files = sorted((p for p in media.iterdir() if p.is_file() and not p.name.startswith('.')
                    and p.suffix.lower() in PHOTOS | VIDEOS), key=lambda p: p.name.casefold())
    if not 1 <= len(files) <= 60:
        raise ValueError('Place 1–60 supported local photos/videos directly in the media folder.')
    shots, pictures, missing = [], [], []
    for i, path in enumerate(files, 1):
        path = source(media, path.name, PHOTOS | VIDEOS)
        video = path.suffix.lower() in VIDEOS
        if video:
            frames = list(raw_images(['-threads', '3'] + local(path) + ['-vf', scaled(320, 180)], 320, 180, 1))
            if not frames:
                raise ValueError(f'No frames: {path.name}')
            im = frames[0]
        else:
            im = still(path)
            im.thumbnail((320, 180))
        pictures.append((im, f'{i:02d}   ' + ('VIDEO' if video else 'PHOTO')))
        side = path.with_name(path.name+'.credit.txt')
        line = side.read_text(encoding='utf-8-sig').strip() if side.is_file() and not side.is_symlink() else a.credit
        if not line:
            missing.append(i)
        shot = {'file': path.name, 'caption': '', 'credit': line}
        if video:
            shot['start'] = 0
        shots.append(shot)
    title = text(a.title, 'title')
    if not title:
        raise ValueError('Provide a title')
    plan = {'title': title, 'ending': '', 'media': str(media), 'seconds': a.seconds,
            'portrait': a.portrait, 'style': a.style, 'music': 'auto', 'shots': shots}
    counts = allocate(shots, a.seconds, a.style)
    project.mkdir(parents=True, exist_ok=True)
    sheet(pictures, project/'sources.jpg')
    write_json(project/'plan.json', plan)
    return {'plan': str(project/'plan.json'), 'sheet': str(project/'sources.jpg'), 'missing_credits': missing,
            'style': a.style, 'durations': [round(x/FPS, 3) for x in counts]}


def score(total, style=DEFAULT_STYLE):
    """Original pentatonic instrumental; local synthesis, no sound samples or model calls."""
    theme = preset(style)
    audio = np.zeros((total, 2), dtype='f')
    beat = theme.beat*SR//FPS
    rng = np.random.default_rng(109)
    chords = [(38, 50, 57, 66), (35, 47, 54, 62), (31, 43, 50, 59), (33, 45, 52, 64)]
    melody = [62, 66, 69, 71, 74, 69, 66, 64, 62, 64, 66, 69, 71, 74, 69, 64]

    def add(i, wavelet, pan):
        n = min(total-i, len(wavelet))
        if n > 0:
            audio[i:i+n, 0] += wavelet[:n]*(1-pan)
            audio[i:i+n, 1] += wavelet[:n]*(1+pan)

    z = np.arange(beat*5, dtype='f') / SR
    chord_env = np.minimum(1, z/.45) * np.minimum(1, (z[-1]-z)/.70)
    t = np.arange(beat*3, dtype='f') / SR
    kick = np.sin(2*np.pi*(54*t+.92*(1-np.exp(-t*35))))
    drum = theme.drum*kick*np.exp(-6*t)*np.minimum(t*180, 1)
    env = np.minimum(t*330, 1) * np.minimum(1, (t[-1]-t)/.2)
    bent = t+.0004*(1-np.exp(-35*t))

    @lru_cache(maxsize=24)
    def note_wave(note):
        phase = 2*np.pi*440*2**((note+theme.transpose-69)/12)*bent
        pluck = sum(amp*np.sin(phase*k*(1+.00009*k*k))*np.exp(-(2.5+.92*k)*t)
                    for k, amp in enumerate((0, 1, .45, .31, .12, .06)) if k)
        return env*pluck

    for b, i in enumerate(range(0, total, beat)):
        chord = chords[b//4 % 4]
        if b % 4 == 0:
            for j, note in enumerate(chord):
                phase = 2*np.pi*440*2**((note+theme.transpose-69)/12)*z
                add(i, chord_env*(.073*np.sin(phase)+.027*np.sin(phase*1.002)), .17*(-1)**j)
        if b % 2 == 0 or style == 'neon':
            add(i, drum, 0)
        for half, note in enumerate([melody[b % 16], chord[1+(b%3)]+12]):
            if half and style in ('ink', 'noir'):
                continue
            add(i+half*beat//2, note_wave(note)*(.19 if not half else .067), rng.uniform(-.32, .32))
    for delay, gain in ((.078, .14), (.23, .12), (.469, .17)):
        k = round(SR*delay)
        audio[k:] += gain*audio[:-k, ::-1]
    return audio


def soundtrack(plan, media, total, path):
    name = plan.get('music', 'auto')
    if name == 'auto':
        style = plan.get('style', DEFAULT_STYLE)
        audio = score(total, style)
        credit = f'Music: locally synthesized instrumental, {preset(style).bpm} BPM.'
    else:
        p = source(media, name, AUDIO)
        line = text(plan.get('music_credit', ''), 'music_credit', 3000)
        if not line:
            raise ValueError('Provide music_credit for the local track')
        buf = checked(cmd()+local(p)+['-t', str(total/SR), '-vn', '-ar', str(SR), '-ac', '2', '-f', 'f32le', 'pipe:1']).stdout
        vals = np.frombuffer(buf, '<f4').reshape(-1, 2)
        if len(vals) < SR//2:
            raise ValueError('Music file is empty or shorter than 0.5 seconds')
        audio = np.tile(vals, (math.ceil(total/len(vals)), 1))[:total]
        credit = f'Music: {name} | {line} | trimmed or repeated, level and fades adjusted.'
    n = min(total//3, int(SR*1.35))
    audio[:min(n, 4800)] *= np.linspace(0, 1, min(n, 4800))[:, None]
    audio[-n:] *= np.linspace(1, 0, n)[:, None]**1.4
    peak = float(np.max(np.abs(audio)))
    if not math.isfinite(peak) or peak < 1e-5:
        raise ValueError('Soundtrack is silent or invalid')
    with wave.open(str(path), 'wb') as out:
        out.setparams((2, 2, SR, total, 'NONE', 'NONE'))
        out.writeframes(np.int16(audio*(.82*32767/peak)).astype('<i2').tobytes())
    return credit


def overlay(size, face, title, sub, large, theme):
    w, h = size
    if not (title or sub):
        return None
    unit = min(w, h)
    band = int(unit*(.47 if large else .35))
    mask = np.uint8(192*np.linspace(0, 1, band)**1.15).reshape(-1, 1)
    plate = Image.new('RGBA', (w, band), (4, 10, 16, 0))
    plate.putalpha(Image.fromarray(mask).resize(plate.size))
    ink = Image.new('RGBA', plate.size)
    draw = ImageDraw.Draw(ink)
    x = round(.062*w)
    y = band-round(.112*unit)
    for line, factor, color in [(sub, .035, theme.accent), (title, .113 if large else .075, theme.title)]:
        if not line:
            continue
        pt = round(unit*factor)
        f = font(face, pt)
        if f.getlength(line) > w-2*x:
            pt = int(pt*(w-2*x)/f.getlength(line))
            if pt < unit*.026:
                raise ValueError('Shorten caption: '+line)
            f = font(face, pt)
        missing = bytes(f.getmask('\uffff'))
        if any(not ch.isspace() and bytes(f.getmask(ch)) == missing for ch in set(line)):
            raise ValueError('Font lacks a subtitle glyph; change --font or text: '+line)
        draw.text((x, y), line, font=f, fill=color, anchor='ls', stroke_width=max(1, pt//48), stroke_fill=(8, 18, 25, 128))
        y -= round(pt*1.47)
    draw.rectangle((x, band-round(unit*.073), x+round(unit*.098), band-round(unit*.069)), fill=theme.accent)
    plate.alpha_composite(ink)
    return plate


def photo_region(im, region):
    if not isinstance(region, list) or len(region) != 4:
        raise ValueError('region must be [left, top, right, bottom]')
    box = tuple(round(num(v, 0, 1, 'region') * d) for v, d in zip(region, im.size * 2))
    if box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError('Photo region must have positive width and height')
    return im.crop(box)


def photo_frame(im, size, box, style):
    return stylize(im.resize(size, RES.BICUBIC, box=box), style)


def frame_jobs(path, shot, size, n, index, style):
    """Yield independent jobs; the main thread alone reads and advances the decoder."""
    theme = preset(style)
    w, h = size
    focus = shot.get('focus', [.5, .5])
    if not isinstance(focus, list) or len(focus) != 2:
        raise ValueError('focus must be [x, y]')
    x, y = [num(v, 0, 1, 'focus') for v in focus]
    start = num(shot.get('start', 0), 0, 86400, 'start')
    if path.suffix.lower() in PHOTOS:
        if start:
            raise ValueError('Only video supports start')
        im = still(path)
        if 'region' in shot:
            im = photo_region(im, shot['region'])
        motion = shot.get('motion', 'in' if index % 2 == 0 else 'out')
        if motion not in ('in', 'out', 'still'):
            raise ValueError('Photo motion must be in, out or still')
        for j in range(n):
            t = j/(n-1)
            t = t*t*(3-2*t)
            z = {'in': t, 'out': 1-t, 'still': 0}[motion]
            cw = min(im.width, im.height*w/h)/(1+theme.zoom*z)
            ch = min(im.height, cw*h/w)
            l, top = (im.width-cw)*x, (im.height-ch)*y
            box = (l, top, min(im.width, l+cw), min(im.height, top+ch))
            if motion == 'still':
                # Caption fades must never mutate the shared base image.
                base = photo_frame(im, size, box, style)
                for _ in range(n):
                    yield base.copy
                return
            yield partial(photo_frame, im, size, box, style)
    else:
        if 'region' in shot:
            raise ValueError('region is only supported for photos; use focus on video')
        vf = (f'fps={FPS}:start_time=0,scale={w}:{h}:force_original_aspect_ratio=increase,'
              f'crop={w}:{h}:(iw-ow)*{x}:(ih-oh)*{y},setsar=1')
        args = ['-threads', '3', '-ss', str(start)] + local(path) + ['-vf', vf]
        count = 0
        for im in raw_images(args, w, h, n):
            count += 1
            yield partial(stylize, im, style)
        if count != n:
            raise ValueError(f'Need {n/FPS:.3f}s from {start}s, decoded {count/FPS:.3f}s. Reduce start or seconds.')


def ordered_frames(pool, workers, jobs, art, black, start, count, total):
    """Bound memory to a few frames; submit in parallel but never reorder cuts."""
    mask = art.getchannel('A') if art is not None else None

    def paint(j, build):
        im = build()
        if mask is not None:
            opacity = min(1, (j+1)/6, (count-j)/5)
            alpha = mask if opacity == 1 else mask.point(lambda a: round(a*opacity))
            im.paste(art, (0, im.height-art.height), alpha)
        pos = start+j
        fade = min(1, (pos+1)/7, (total-1-pos)/min(15, count//2))
        if fade < 1:
            im = Image.blend(black, im, fade)
        return im.tobytes()

    pending = deque()
    try:
        for j, build in enumerate(jobs):
            if workers == 1:
                yield paint(j, build)
                continue
            pending.append(pool.submit(paint, j, build))
            if len(pending) >= workers+1:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()
    finally:
        for task in pending:
            task.cancel()
        jobs.close()


def encode(job, tracks, face, size, audio, dest, workers):
    style = job['style']
    theme = preset(style)
    w, h = size
    cmdline = cmd()+['-f', 'rawvideo', '-pixel_format', 'rgb24', '-video_size', f'{w}x{h}',
                     '-framerate', str(FPS), '-i', 'pipe:0', '-i', str(audio), '-map', '0:v:0', '-map', '1:a:0',
                     '-vf', 'scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv420p',
                     '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709',
                     '-c:v', 'libx264', '-threads:v', '5', '-preset', 'veryfast', '-crf', '18', '-g', '48',
                     '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', '-metadata',
                     'title='+job['title'], '-metadata', 'comment=Source credits: credits.txt', str(dest)]
    black = Image.new('RGB', size, '#05090c')
    total = sum(n for _, _, n in tracks)
    times, pos = [], 0
    with ThreadPoolExecutor(max_workers=workers) as pool, sp.Popen(cmdline, stdin=sp.PIPE) as process:
        try:
            for i, (path, shot, count) in enumerate(tracks):
                default = job['title'] if not i else job.get('ending', '') if i == len(tracks)-1 else ''
                title = text(shot.get('caption', ''), 'caption') or text(default, 'title')
                sub = text(shot.get('sub', ''), 'sub')
                art = overlay(size, face, title, sub, i in (0, len(tracks)-1), theme)
                times.append({'file': path.name, 'first_frame': pos, 'frames': count,
                              'start': shot.get('start', 0), 'caption': title})
                try:
                    jobs = frame_jobs(path, shot, size, count, i, style)
                    for data in ordered_frames(pool, workers, jobs, art, black, pos, count, total):
                        process.stdin.write(data)
                        pos += 1
                except (ValueError, OSError) as err:
                    raise ValueError(f'Shot {i+1} ({path.name}): {err}') from err
            process.stdin.close()
            if process.wait(timeout=60) or pos != total:
                raise ValueError('Encoder did not finish all frames')
        finally:
            if process.poll() is None:
                process.kill()
    return times


def verify(folder, size, times):
    video = folder/'film.mp4'
    count = sum(t['frames'] for t in times)
    ids = [x['first_frame'] + x['frames']//2 for x in times]
    expr = '+'.join(f'eq(n\\,{i})' for i in ids)
    # One decoder, two outputs: count every frame on the first stream; retain only midpoints.
    graph = f'[0:v:0]split=2[whole][sample];[sample]select={expr}[picked]'
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        args = [ffmpeg(), '-hide_banner', '-nostdin', '-xerror', '-progress', 'pipe:1', '-nostats',
                '-i', str(video), '-filter_complex', graph, '-map', '[whole]', '-map', '0:a:0',
                '-fps_mode', 'passthrough', '-af', 'volumedetect', '-f', 'null', '-',
                '-map', '[picked]', '-fps_mode', 'passthrough', '-threads:v', '2', '-q:v', '2',
                str(Path(tmp)/'pick-%03d.jpg')]
        r = checked(args, 180)
        picks = sorted(Path(tmp).glob('pick-*.jpg'))
        if len(picks) != len(ids):
            raise ValueError('Could not inspect all encoded shots')
        thumbs = []
        for path in picks:
            with Image.open(path) as im:
                im.draft('RGB', (320, 180))
                thumbs.append(im.convert('RGB'))
        shutil.copyfile(picks[0], folder/'cover.jpg')
    stats = dict(line.split('=', 1) for line in r.stdout.decode().splitlines() if '=' in line)
    log = r.stderr.decode(errors='replace')
    elapsed = int(stats.get('out_time_us', 0))/1e6
    peak = re.search(r'max_volume: ([-.\d]+) dB', log)
    w, h = size
    if (int(stats.get('frame', -1)) != count or abs(elapsed-count/FPS) > .08 or
            not re.search(fr'Video: h264.*{w}x{h}', log) or 'Audio: aac' not in log or
            not peak or float(peak[1]) < -60):
        raise ValueError('Full decode failed: check frame count, dimensions, soundtrack or duration')
    sheet([(im, f'{i+1:02d}   {ids[i]/FPS:.2f}s') for i, im in enumerate(thumbs)], folder/'preview.jpg')
    return {'frames': count, 'seconds': count/FPS, 'decoded_seconds': elapsed, 'fps': FPS, 'size': size,
            'peak_db': float(peak[1]), 'full_decode': True, 'shots': times}


def render(a):
    started = time.perf_counter()
    workers = a.workers or max(1, min(4, (os.cpu_count() or 2)//2))
    root = a.project.resolve()
    plan = json.loads((root/'plan.json').read_text(encoding='utf-8-sig'))
    if not isinstance(plan, dict) or not text(plan.get('title'), 'title'):
        raise ValueError('plan.json requires a title')
    if not isinstance(plan.get('portrait', False), bool):
        raise ValueError('portrait must be true or false')
    style = a.style if a.style is not None else plan.get('style', DEFAULT_STYLE)
    theme = preset(style)
    plan['style'] = style  # In-memory override only; the original edit remains reusable.
    media = Path(plan['media']).resolve()
    face = font_file(a.font)
    counts = allocate(plan['shots'], plan['seconds'], style)
    size = (640, 360) if a.draft else (1920, 1080)
    if plan.get('portrait'):
        size = size[::-1]
    tracks, credits, missing = [], {}, []
    for i, (shot, n) in enumerate(zip(plan['shots'], counts), 1):
        unknown = set(shot)-{'file', 'caption', 'credit', 'start', 'seconds', 'focus', 'region', 'sub', 'motion'}
        if unknown:
            raise ValueError(f'Shot {i}: unknown fields {sorted(unknown)}')
        path = source(media, shot.get('file'), PHOTOS | VIDEOS)
        line = text(shot.get('credit', ''), f'shot {i} credit', 3000)
        if not line:
            missing.append(i)
        elif path.name in credits and credits[path.name] != line:
            raise ValueError(f'Conflicting credits for {path.name}')
        if line:
            credits[path.name] = line
        tracks.append((path, shot, n))
    if missing and not a.draft:
        raise ValueError(f'Fill credit for shots {missing} after checking source and permission; use --draft for review')
    label = 'draft' if a.draft else 'final'
    out = root/label
    idx = 1
    while out.exists():
        idx += 1
        out = root/f'{label}-{idx:02d}'
    with tempfile.TemporaryDirectory(prefix='.work-', dir=root) as tmp:
        folder = Path(tmp)/'movie'
        folder.mkdir()
        audio = Path(tmp)/'music.wav'
        music = soundtrack(plan, media, sum(counts)*(SR//FPS), audio)
        prepared = time.perf_counter()
        times = encode(plan, tracks, face, size, audio, folder/'film.mp4', workers)
        encoded = time.perf_counter()
        report = verify(folder, size, times)
        elapsed = {'prepare': round(prepared-started, 3), 'encode': round(encoded-prepared, 3),
                   'verify': round(time.perf_counter()-encoded, 3)}
        report.update(missing_credits=missing, draft=a.draft, style=style, grid_bpm=theme.bpm,
                      workers=workers, elapsed_seconds=elapsed)
        lines = [plan['title'], f'Visual treatment: {style}.',
                 'Edited excerpts: cut, cropped, resized and captioned. Photos may include digital motion.',
                 'Source audio replaced. Original works retain their respective licenses.', music, '']
        if missing:
            lines.append('DRAFT: unverified sources at shots '+str(missing))
        lines.extend(f'{name} | {line}' for name, line in credits.items())
        (folder/'credits.txt').write_text('\n'.join(lines)+'\n', encoding='utf-8-sig')
        write_json(folder/'check.json', report)
        folder.rename(out)
    return {'output': str(out), 'video': str(out/'film.mp4'), 'preview': str(out/'preview.jpg'),
            'frames': report['frames'], 'size': size, 'seconds': report['seconds'], 'full_decode': True,
            'style': style, 'grid_bpm': theme.bpm, 'missing_credits': missing,
            'workers': workers, 'elapsed_seconds': elapsed,
            'review': 'Check the chosen style, composition, captions and rights before sharing.'}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(required=True)
    d = sub.add_parser('doctor', help='Check encoders and font')
    d.add_argument('--font')
    d.set_defaults(call=doctor)
    looks = sub.add_parser('styles', help='List built-in looks or compare them on one image')
    looks.add_argument('--image', type=Path)
    looks.add_argument('--output', type=Path)
    looks.set_defaults(call=styles)
    b = sub.add_parser('plan', help='Index a local folder without changing sources')
    b.add_argument('--style', choices=STYLES, default=DEFAULT_STYLE, help='Save the project look')
    b.add_argument('media', type=Path)
    b.add_argument('project', type=Path)
    b.add_argument('--title', required=True)
    b.add_argument('--seconds', type=float, default=30)
    b.add_argument('--portrait', action='store_true')
    b.add_argument('--credit', default='', help='Verified common credit for files without sidecars')
    b.set_defaults(call=create_plan)
    s = sub.add_parser('scan', help='Sample a video and list likely hard cuts')
    s.add_argument('video', type=Path)
    s.add_argument('output', type=Path)
    s.add_argument('--start', type=float, default=0)
    s.add_argument('--span', type=float, default=30)
    s.add_argument('--step', type=float, default=1)
    s.set_defaults(call=scan)
    r = sub.add_parser('render', help='Render plan.json and verify every frame')
    r.add_argument('project', type=Path)
    r.add_argument('--draft', action='store_true')
    r.add_argument('--style', choices=STYLES, help='Override the project look for this render only')
    r.add_argument('--font')
    r.add_argument('--workers', type=int, choices=range(1, 9), help='Frame workers (default: auto, up to 4; 1 for low memory)')
    r.set_defaults(call=render)
    a = p.parse_args()
    try:
        print(json.dumps({'status': 'ok', 'data': a.call(a)}, ensure_ascii=False))
    except (ValueError, KeyError, TypeError, OSError, sp.SubprocessError, Image.DecompressionBombError) as exc:
        print(json.dumps({'status': 'error', 'error': str(exc)}, ensure_ascii=False))
        return 1
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.exit(main())
