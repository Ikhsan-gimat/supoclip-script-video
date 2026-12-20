"""Cheap local editing cues. Peaks and motion are evidence, not emotion labels."""
from __future__ import annotations

import array
import re
import subprocess
from pathlib import Path

_cache: dict[tuple, dict] = {}


def analyze(source: Path, duration: float) -> dict:
    key = (str(source), source.stat().st_mtime_ns, source.stat().st_size, round(duration, 2))
    if key in _cache:
        return _cache[key]
    duration = min(duration, 120)
    audio = subprocess.run(
        ['ffmpeg', '-v', 'info', '-t', str(duration), '-i', str(source),
         '-af', 'silencedetect=noise=-35dB:d=0.35,astats=metadata=1:reset=1',
         '-vn', '-f', 'null', '-'], capture_output=True, text=True, timeout=45,
    ).stderr
    silence = []
    starts = [float(t) for t in re.findall(r'silence_start: ([0-9.]+)', audio)]
    ends = [float(t) for t in re.findall(r'silence_end: ([0-9.]+)', audio)]
    for start, end in zip(starts, ends):
        silence.append([round(start, 2), round(end, 2)])
    # 2 fps, 48x27 grayscale: bounded raw bytes even for a two-minute clip.
    raw = subprocess.check_output(
        ['ffmpeg', '-v', 'error', '-t', str(duration), '-i', str(source),
         '-vf', 'fps=2,scale=48:27,format=gray', '-an', '-f', 'rawvideo', '-'], timeout=45,
    )
    frame_size = 48 * 27
    changes = []
    previous = None
    for index in range(0, len(raw) - frame_size + 1, frame_size):
        frame = raw[index:index + frame_size]
        if previous is not None:
            delta = sum(abs(a - b) for a, b in zip(frame, previous)) / frame_size
            if delta >= 18:
                changes.append((round(index / frame_size / 2, 2), round(delta, 1)))
        previous = frame
    # Loudness peaks from half-second PCM windows; no speech or mood inference.
    pcm = subprocess.check_output(
        ['ffmpeg', '-v', 'error', '-t', str(duration), '-i', str(source),
         '-vn', '-ac', '1', '-ar', '8000', '-f', 's16le', '-'], timeout=45,
    )
    samples = array.array('h')
    samples.frombytes(pcm[:len(pcm) // 2 * 2])
    levels = []
    for offset in range(0, len(samples), 4000):
        part = samples[offset:offset + 4000]
        if part:
            levels.append((round(offset / 8000, 2), round(sum(abs(x) for x in part) / len(part) / 32768, 3)))
    peaks = sorted(levels, key=lambda x: x[1], reverse=True)[:6]
    motion = sorted(changes, key=lambda x: x[1], reverse=True)[:8]
    result = {'silence': silence[:30], 'loudness_peaks': sorted(peaks),
              'visual_changes': sorted(motion)}
    if len(_cache) >= 8:
        _cache.pop(next(iter(_cache)))
    _cache[key] = result
    return result
