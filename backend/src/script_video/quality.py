"""Deterministic Script-to-Video export gate, independent of AI Montage reviews."""
import json
import math
import subprocess
from pathlib import Path


def verify_export(path: Path, expected_duration: float) -> dict:
    probe = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path),
    ], timeout=30))
    streams = {s['codec_type']: s for s in probe['streams'] if s['codec_type'] in ('video', 'audio')}
    if set(streams) != {'video', 'audio'}:
        raise ValueError('Script-to-Video export is missing video or audio')
    video, audio = streams['video'], streams['audio']
    if (video['codec_name'] != 'h264' or video['width'] != 1080 or video['height'] != 1920
            or video.get('pix_fmt') != 'yuv420p' or audio['codec_name'] != 'aac'
            or int(audio.get('sample_rate', 0)) != 48000):
        raise ValueError('Script-to-Video export does not meet the vertical H.264/AAC profile')
    durations = [float(s.get('duration', 0)) for s in (video, audio)]
    if any(not math.isfinite(d) or abs(d-expected_duration) > .12 for d in durations):
        raise ValueError('Script-to-Video export duration differs from the complete narration timeline')
    if abs(durations[0]-durations[1]) > .12:
        raise ValueError('Script-to-Video audio/video synchronization check failed')
    return {'video_duration': durations[0], 'audio_duration': durations[1], 'profile': '1080x1920 H.264/AAC'}
