"""Bounded local visual measurements; suggestions never select or retime shots."""
from __future__ import annotations

import tempfile
import time
from pathlib import Path

import cv2
import numpy as np

from ..editor_document import run_render
from ..media.ffmpeg import ffprobe_video_size
from .schema import Scene, Timing
from .tracking import Detector, SubjectTrack

ANALYSIS_TIMEOUT_SECONDS = 120


def needs_tracker(scene: Scene, fit: str) -> bool:
    framing = scene.framing
    if not framing:
        return fit == 'adaptive'
    if framing.intervals:
        return framing.verify_subject and any(i.mode == 'crop' for i in framing.intervals)
    return framing.mode == 'adaptive' and not framing.focus


def measure(source: Path, timing: Timing, *, track=False, should_cancel=None) -> dict:
    # Decode once per shot. Only automatic adaptive framing needs RGB samples.
    span = timing.source_end-timing.source_start
    rate = min(60/span, max(2, 1/span))
    if should_cancel and should_cancel():
        raise InterruptedError('Visual analysis cancelled')
    with tempfile.TemporaryDirectory(prefix='script-analysis-') as temporary:
        directory = Path(temporary)
        frames = directory/'frames.raw'
        filter_spec = 'scale=160:90,format=gray'
        frame_bytes = 160*90
        if track:
            width, height = ffprobe_video_size(source)
            scale = 416/max(width, height)
            w, h = max(1, round(width*scale)), max(1, round(height*scale))
            rect = ((416-w)//2, (416-h)//2, w, h)
            filter_spec = f'format=rgb24,scale={w}:{h},pad=416:416:{rect[0]}:{rect[1]}'
            frame_bytes = 416*416*3
            detector, tracker = Detector(), SubjectTrack()
        detected = []
        signatures = []
        command = ['ffmpeg', '-y', '-v', 'error', '-threads', '1', '-ss', str(timing.source_start),
                   '-t', str(span), '-i', str(source), '-filter_threads', '1',
                   '-vf', f'fps={rate},{filter_spec}',
                   '-frames:v', '60', '-an', '-threads', '1', '-f', 'rawvideo', str(frames)]
        deadline = time.monotonic()+ANALYSIS_TIMEOUT_SECONDS
        def stop():
            return bool(should_cancel and should_cancel()) or time.monotonic() >= deadline
        try:
            # Reuse the polling renderer so cancellation never blocks on a pipe read.
            # Bounded scratch storage, independent of source resolution and duration.
            run_render(command, directory, 'visual-check', span, should_cancel=stop)
        except InterruptedError:
            if should_cancel and should_cancel():
                raise
            return {'brightness': .5, 'contrast': .5, 'focus': [], 'samples': 0,
                    'warnings': [f'Scene {timing.id}: local analysis timed out; review source quality and framing.']}
        previous, levels, contrasts, details, motion, focus = None, [], [], [], [], []
        with frames.open('rb') as stream:
            while True:
                if should_cancel and should_cancel():
                    raise InterruptedError('Visual analysis cancelled')
                raw = stream.read(frame_bytes)
                if len(raw) != frame_bytes:
                    break
                if track:
                    if time.monotonic() >= deadline:
                        return {'brightness': .5, 'contrast': .5, 'focus': [], 'samples': 0,
                                'warnings': [f'Scene {timing.id}: subject tracking timed out; review framing.']}
                    rgb = np.frombuffer(raw, dtype=np.uint8).reshape(416, 416, 3)
                    at = len(levels)/rate/timing.effective_speed
                    detected.append(tracker.region(detector.detect(rgb, rect), at))
                    x, y, w, h = rect
                    small = cv2.resize(rgb[y:y+h, x:x+w], (160, 90), interpolation=cv2.INTER_AREA)
                    frame = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
                else:
                    frame = np.frombuffer(raw, dtype=np.uint8).reshape(90, 160)
                thumb = cv2.resize(frame, (9, 8), interpolation=cv2.INTER_AREA)
                bits = np.packbits(thumb[:, 1:] > thumb[:, :-1])
                signatures.append((int.from_bytes(bits.tobytes(), 'big'), int(thumb.mean())))
                levels.append(float(np.median(frame))/255)
                contrasts.append(float(np.percentile(frame, 90)-np.percentile(frame, 10))/255)
                details.append(float(cv2.Laplacian(frame, cv2.CV_32F).var()))
                if previous is not None:
                    delta = cv2.absdiff(frame, previous)
                    motion.append(float(delta.mean()))
                    mask = (delta > 18).astype(np.uint8)
                    # Ignore HUD edges. Global camera movement is deliberately uncertain.
                    mask[:9] = 0
                    mask[81:] = 0
                    mask[:, :8] = 0
                    mask[:, 152:] = 0
                    _, xs = np.nonzero(mask)
                    if 15 < len(xs) < 160*90*.3:
                        lo, hi = np.percentile(xs, [5, 95])/160
                        focus.append({'time': (len(levels)-1)/rate/timing.effective_speed,
                                      'x': float((lo+hi)/2), 'width': float(hi-lo)})
                previous = frame.copy()
    if not levels:
        raise ValueError(f'Scene {timing.id}: source contains no readable frames')
    warnings = []
    if motion and float(np.median(motion)) < 1:
        warnings.append(f'Scene {timing.id}: mostly static footage; review before export.')
    if sum(value < .025 for value in levels) > len(levels)*.7:
        warnings.append(f'Scene {timing.id}: mostly black or extremely dark frames; check source quality.')
    elif float(np.median(details)) < 3:
        warnings.append(f'Scene {timing.id}: very little image detail; check for blur, loading screens or blank footage.')
    subject_samples = detected if any(detected) else []
    if subject_samples:
        # Bridge isolated missed detections only. A long unobserved interval
        # could hide a cut to another subject, so evaluate safe runs separately.
        longest_gap = gap = 0
        for region in detected:
            gap = 0 if region else gap+1
            longest_gap = max(longest_gap, gap)
        focus = [point for point in detected if point] if longest_gap/rate/timing.effective_speed <= 1 else []
    return {'brightness': float(np.median(levels)), 'contrast': float(np.median(contrasts)),
            'focus': focus, 'subject_samples': subject_samples, 'sample_period': 1/rate/timing.effective_speed,
            'samples': len(levels), 'signature': signatures, 'warnings': warnings}


def repeated_scene_warning(timing, signature, earlier):
    """Compare a short sequence of perceptual fingerprints, ignoring source reuse
    already reported by the timeline and uninformative static screens."""
    if len(signature) < 4:
        return None
    def sampled(sequence):
        return [sequence[i] for i in np.linspace(0, len(sequence)-1, 8, dtype=int)]
    current = sampled(signature)
    if max((current[0][0] ^ bits).bit_count() for bits, _ in current) < 8:
        return None
    for other, previous in earlier:
        if len(previous) < 4 or (timing.source_start < other.source_end and other.source_start < timing.source_end):
            continue
        matches = sum((a ^ b).bit_count() <= 7 and abs(x-y) <= 16
                      for (a,x), (b,y) in zip(current, sampled(previous)))
        if matches >= 7:
            return f'Scene {timing.id}: footage looks repeated from scene {other.id}; review before export.'
    return None


def tracking_windows(samples, period, duration, fraction):
    """Keep contiguous, verifiably safe camera runs; suppress short layout flashes."""
    windows, points = [], []

    def finish(end):
        if len(points) >= 2 and end-points[0]['time'] >= .85:
            windows.append((points[0]['time'], end, points.copy()))
        points.clear()

    for index, hint in enumerate(samples):
        at = index*period
        if hint is None or hint['width'] > fraction:
            finish(at)
            continue
        target = float(np.clip(hint['x'], fraction/2, 1-fraction/2))
        center = target
        if points:
            last = points[-1]['x']
            center = float(np.clip(target, last-.12*period, last+.12*period))
            if abs(hint['x']-center) + hint['width']/2 > fraction/2+.001:
                finish(at)
                continue
        points.append({'time': at, 'x': center})
    finish(duration)
    return windows


def verified_window(interval, analysis, fraction):
    """Use one continuous close-up per proposed beat. Keep wide where the subject is lost."""
    samples = analysis.get('subject_samples', [])
    period = analysis.get('sample_period', 0)
    if not samples or not 0 < period <= 1:
        return None
    # Prefer the proposed composition within the range of centers that keep
    # every prominent subject visible. Never carry a detection across a missing sample.
    constrained = []
    end_x = interval.end_x if interval.end_x is not None else interval.x
    for i, subject in enumerate(samples):
        at = i*period
        if subject is None or subject['width'] > fraction or not interval.start <= at < interval.end:
            constrained.append(None)
            continue
        progress = (at-interval.start)/(interval.end-interval.start)
        proposed = interval.x + (end_x-interval.x)*progress
        margin = (fraction-subject['width'])/2
        center = proposed if abs(proposed-subject['x']) <= margin else subject['x']
        # A symmetric bound around the chosen center protects both edges of
        # the detected region during the existing speed-limited tracking pass.
        width = min(fraction, subject['width']+2*abs(center-subject['x']))
        constrained.append({'x': float(center), 'width': width})
    candidates = tracking_windows(constrained, period, min(interval.end,len(samples)*period), fraction)
    candidates = [(start,min(end,interval.end),path) for start,end,path in candidates
                  if min(end,interval.end)-start >= .85]
    return max(candidates, key=lambda run: run[1]-run[0], default=None)


def camera_expression(points, centers):
    # Add displacements with clamped time. This avoids deeply nested if()
    # expressions for long paths and holds the camera before/after each run.
    terms = [f'{centers[0]:.6f}']
    for i in range(len(points)-1):
        start, end = points[i]['time'], points[i+1]['time']
        u = f'clip((t-{start:.6f})/{max(.001,end-start):.6f},0,1)'
        terms.append(f'({centers[i+1]-centers[i]:.6f})*{u}*{u}*(3-2*{u})')
    return '('+'+'.join(terms)+')*iw-ow/2'


def geometry(source: Path, scene: Scene, timing: Timing, fit: str, analysis: dict) -> tuple[str, list[str]]:
    width, height = ffprobe_video_size(source)
    crop_fraction = min(1, (height*9/16)/width)
    mode = scene.framing.mode if scene.framing else fit
    tracking = mode == 'adaptive'
    hints = [point.model_dump() for point in scene.framing.focus] if scene.framing and scene.framing.focus else analysis['focus']
    manual = bool(scene.framing and scene.framing.focus)
    indices = np.linspace(0, len(hints)-1, min(32, len(hints)), dtype=int) if hints else []
    points = [hints[index] for index in indices]
    centers = [max(crop_fraction/2, min(1-crop_fraction/2, p['x'])) for p in points]
    if not manual:
        for i in range(1, len(centers)):
            delta = .12*max(.001, points[i]['time']-points[i-1]['time'])
            centers[i] = max(centers[i-1]-delta, min(centers[i-1]+delta, centers[i]))

    def loses_subject() -> bool:
        # Check ALL measured regions against the actual smoothed, reduced path.
        # A speed-limited camera must fall back rather than lag outside the action.
        for hint in hints:
            center = centers[-1]
            if hint['time'] <= points[0]['time']:
                center = centers[0]
            else:
                for i in range(len(points)-1):
                    if hint['time'] <= points[i+1]['time']:
                        u = max(0, min(1, (hint['time']-points[i]['time'])/
                                       (points[i+1]['time']-points[i]['time'])))
                        center = centers[i]+(centers[i+1]-centers[i])*u*u*(3-2*u)
                        break
            left, right = max(0, hint['x']-hint['width']/2), min(1, hint['x']+hint['width']/2)
            if left < center-crop_fraction/2-.001 or right > center+crop_fraction/2+.001:
                return True
        return False
    warnings = []
    windows = []
    if scene.framing and scene.framing.intervals:
        # The wide canvas covers gaps and explicit contain intervals. Both
        # branches share PTS, including frame-accurate cuts at interval edges.
        mode = 'contain'
        if crop_fraction < 1:
            for interval in scene.framing.intervals:
                if interval.mode == 'crop':
                    if scene.framing.verify_subject:
                        window = verified_window(interval, analysis, crop_fraction)
                        if window:
                            windows.append(window)
                        else:
                            warnings.append(f'Scene {scene.id}: proposed close-up at {interval.start:.2f}s has no stable subject; using full gameplay.')
                        continue
                    end_x = interval.end_x if interval.end_x is not None else interval.x
                    path = [{'time': t, 'x': max(crop_fraction/2, min(1-crop_fraction/2, x))}
                            for t, x in [(interval.start, interval.x), (interval.end, end_x)]]
                    windows.append((interval.start, interval.end, path))
    elif mode == 'adaptive':
        sparse = not (scene.framing and scene.framing.focus) and len(hints) < max(1, (analysis.get('samples', 2)-1)*.5)
        unsafe = (height > width*16/9+1 or
                  (crop_fraction < .98 and (not hints or sparse or
                   loses_subject())))
        if unsafe:
            mode = 'contain'
            if not manual and crop_fraction < .98 and analysis.get('subject_samples'):
                windows = tracking_windows(analysis['subject_samples'], analysis['sample_period'],
                                           timing.video_duration, crop_fraction)
            if windows:
                warnings.append(f'Scene {scene.id}: mixed framing; using full gameplay during wide or uncertain action.')
            else:
                warnings.append(f'Scene {scene.id}: uncertain or wide action; preserve full gameplay on blurred background.')
        else:
            mode = 'cover'
    correction = ''
    if scene.brightness == 'auto' and analysis['brightness'] < .28:
        gamma = min(1.35, 1 + (.28-analysis['brightness'])*1.5)
        contrast = 1.04 if analysis['contrast'] < .3 else 1
        correction = f',eq=gamma={gamma:.4f}:contrast={contrast}:saturation=1:gamma_weight=0.7'
    prefix = correction+',setsar=1'
    if mode == 'contain':
        full = ('split=2[fg][bg];[bg]scale=1080:1920:force_original_aspect_ratio=increase,'
                'crop=1080:1920,gblur=sigma=30[back];'
                '[fg]scale=1080:1920:force_original_aspect_ratio=decrease[front];'
                '[back][front]overlay=(W-w)/2:(H-h)/2:shortest=1')
        if not windows:
            return prefix+','+full, warnings
        # The two layouts use the same timed video stream. Switching layouts
        # does not introduce a cut, seek, freeze or change to the audio timeline.
        enable = '+'.join(f'gte(t,{start:.6f})*lt(t,{end:.6f})' for start,end,_ in windows)
        expression = '(iw-ow)/2'
        for start, end, run in reversed(windows):
            path = camera_expression(run, [p['x'] for p in run])
            expression = f'if(gte(t,{start:.6f})*lt(t,{end:.6f}),{path},{expression})'
        return (prefix+',split[wide][track];[wide]'+full+'[canvas];'
                "[track]crop=w='max(2,trunc(ih*9/16/2)*2)':h=ih:"
                f"x='{expression}',scale=1080:1920,setsar=1[subject];[canvas][subject]overlay=enable='{enable}':shortest=1"), warnings
    expression = '(iw-ow)/2'
    if tracking and hints and crop_fraction < .98:
        expression = camera_expression(points, centers)
    return prefix+f",scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920:x='{expression}'", warnings
