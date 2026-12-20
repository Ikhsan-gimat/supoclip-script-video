"""Real media checks for local polish, with no inference calls."""
import json
import subprocess
import wave

import numpy as np
import pytest
from pydantic import ValidationError

from src.script_video.schema import Plan, synchronize
from src.script_video.alignment import align
from src.script_video.audio import DURATIONS, materialize_effect
from src.script_video.visual import measure, geometry
from src.script_video.render import render, render_shots
from src.script_video.quality import verify_export


def command(*args):
    subprocess.run(args, check=True, capture_output=True)


def plan_for(duration=4, **scene):
    return Plan.model_validate({'music_volume': .5, 'scenes': [{
        'id': 'demo', 'source_start': 0, 'source_end': duration,
        'narration': 'Demo', **scene}]})


def test_old_contract_and_advisory_duration_preserve_timing():
    plan = plan_for(61)
    preview = synchronize(plan, 61, {'demo': 61})
    assert preview.duration == preview.scenes[0].video_duration == 61
    assert any('45–60s' in w for w in preview.warnings)
    assert not any('45–60s' in w for w in synchronize(plan_for(50), 50, {'demo': 50}).warnings)


@pytest.mark.parametrize('scene', [
    {'framing': {'focus': [{'time': 2, 'x': .5}, {'time': 1, 'x': .7}]}},
    {'framing': {'focus': [{'x': 1.1}]}},
    {'sound_effects': [{'name': '../../secret'}]},
    {'music_accents': [{'gain': float('nan')}]},
])
def test_invalid_polish_contract(scene):
    with pytest.raises(ValidationError):
        plan_for(**scene)


@pytest.mark.parametrize('scene', [
    {'sound_effects': [{'name': 'impact', 'at': 4}]},
    {'music_accents': [{'at': 3.5, 'duration': 1}]},
    {'framing': {'focus': [{'time': 5, 'x': .5}]}},
])
def test_events_cannot_silently_change_the_narration_timeline(scene):
    with pytest.raises(ValueError, match='shot'):
        synchronize(plan_for(**scene), 4, {'demo': 4})


def test_every_local_effect_is_reproducible_pcm(tmp_path):
    for name, duration in DURATIONS.items():
        path = materialize_effect(name, tmp_path)
        content = path.read_bytes()
        assert materialize_effect(name, tmp_path).read_bytes() == content
        with wave.open(str(path)) as audio:
            assert audio.getnframes()/audio.getframerate() == pytest.approx(duration)
            assert audio.getsampwidth() == 2
        assert np.max(np.abs(np.frombuffer(content[44:], dtype='<i2').astype(float))) > 1000


def test_dark_static_analysis_and_safe_wide_fallback(tmp_path):
    source = tmp_path/'dark.mp4'
    command('ffmpeg', '-y', '-f', 'lavfi', '-i', 'color=0x202020:s=320x180:r=30:d=2',
            '-c:v', 'libx264', str(source))
    plan = plan_for(2)
    timing = synchronize(plan, 2, {'demo': 2}).scenes[0]
    result = measure(source, timing)
    assert result['samples'] <= 60
    assert result['brightness'] < .28
    assert any('static' in w for w in result['warnings'])
    graph, warnings = geometry(source, plan.scenes[0], timing, 'adaptive', result)
    assert 'gblur' in graph and 'eq=gamma' in graph
    assert warnings
    plan.scenes[0].brightness = 'off'
    graph, _ = geometry(source, plan.scenes[0], timing, 'contain', result)
    assert 'eq=gamma' not in graph


def test_adaptive_camera_reaches_annotated_subject_without_losing_wide_action(tmp_path):
    source = tmp_path/'subject.mp4'
    command('ffmpeg', '-y', '-f', 'lavfi', '-i',
            'color=black:s=320x180:r=30:d=2,drawbox=x=30:y=30:w=20:h=120:c=red:t=fill,drawbox=x=270:y=30:w=20:h=120:c=blue:t=fill',
            '-c:v', 'libx264', str(source))
    plan = plan_for(2, brightness='off', framing={'focus': [
        {'x': .125, 'time': 0, 'width': .08}, {'x': .875, 'time': 1.5, 'width': .08}]})
    preview = synchronize(plan, 2, {'demo': 2})
    render_shots(source, tmp_path, plan, preview, 'adaptive')
    for at, channel in [(.05, 0), (1.7, 2)]:
        pixel = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', str(at), '-i',
            str(tmp_path/'scene-0000.mkv'), '-vf', 'scale=1:1', '-frames:v', '1',
            '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'])
        assert pixel[channel] > pixel[2-channel]+15
    plan.scenes[0].framing.focus[0].width = .9
    graph, warnings = geometry(source, plan.scenes[0], preview.scenes[0], 'adaptive', measure(source, preview.scenes[0]))
    assert 'gblur' in graph and warnings


@pytest.mark.parametrize('music_rate,music_channels', [(44100, 1), (48000, 2)])
def test_real_music_ducking_effects_keywords_and_export_preserve_voice(tmp_path, music_rate, music_channels):
    source, voice, music = [tmp_path/name for name in ('source.mp4', 'voice.wav', 'music.wav')]
    command('ffmpeg', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=30:d=4',
            '-f', 'lavfi', '-i', 'sine=frequency=150:duration=4:sample_rate=48000',
            '-c:v', 'libx264', '-c:a', 'aac', str(source))
    command('ffmpeg', '-y', '-f', 'lavfi', '-i',
            "sine=frequency=880:duration=4:sample_rate=48000,volume='if(between(t,1,2),1,0)':eval=frame", str(voice))
    command('ffmpeg', '-y', '-f', 'lavfi', '-i', f'sine=frequency=220:duration=4:sample_rate={music_rate}',
            '-ac', str(music_channels), str(music))
    plan = plan_for(keywords=['demo'], duck_game_audio=True,
                    sound_effects=[{'name': 'impact', 'at': 3.2}],
                    music_accents=[{'at': 2.5, 'duration': .5, 'gain': 1.2}])
    aligned = align(plan, [{'text': 'Demo', 'start': 1, 'end': 2}], 4)
    preview = synchronize(plan, 4, {'demo': 4})
    output = render(source, voice, music, tmp_path/'render', plan, preview, aligned,
                    {'enabled': True, 'karaoke': True, 'size': 76, 'y': .68}, fit='adaptive')
    assert verify_export(output, 4)['audio_duration'] == pytest.approx(4, abs=.05)
    sidecar = json.loads(output.with_suffix('.source_map.json').read_text())
    word = sidecar['montage']['document']['words'][0]
    assert word['highlight'] and (word['start'], word['end']) == (1, 2)
    def pcm(path):
        raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path), '-vn', '-ac', '1',
                                      '-ar', '48000', '-f', 'f32le', '-'])
        return np.frombuffer(raw, dtype='<f4')
    original, clean = pcm(voice), pcm(tmp_path/'render'/'narrator.wav')
    assert len(original) == len(clean)
    assert np.max(np.abs(original-clean)) < .0001
    audio = pcm(output)
    def tone_level(at, frequency=220):
        samples = audio[int(at*48000):int((at+.15)*48000)]
        spectrum = np.abs(np.fft.rfft(samples*np.hanning(len(samples))))
        return float(spectrum[round(frequency*len(samples)/48000)])
    assert tone_level(1.5) < tone_level(.55)*.65
    assert tone_level(2.85) > tone_level(1.5)*1.3
    assert tone_level(1.5, 150) < tone_level(.55, 150)*.8
    assert tone_level(2.85, 150) > tone_level(1.5, 150)*1.2
    # The local impact must make sound near its requested onset, after narration.
    assert np.sqrt(np.mean(audio[int(3.21*48000):int(3.4*48000)]**2)) > .04


def test_automatic_tracking_falls_back_when_smoothing_would_lose_subject(tmp_path, monkeypatch):
    monkeypatch.setattr('src.script_video.visual.ffprobe_video_size', lambda _: (1920, 1080))
    plan = plan_for()
    timing = synchronize(plan, 4, {'demo': 4}).scenes[0]
    # Each region is narrow, but the subject is moving faster than the camera limit.
    analysis = {'brightness': .5, 'contrast': .5, 'samples': 5,
                'focus': [{'time': i*.5, 'x': x, 'width': .08}
                          for i, x in enumerate([.2, .4, .6, .8])], 'warnings': []}
    graph, warnings = geometry(tmp_path/'source.mp4', plan.scenes[0], timing, 'adaptive', analysis)
    assert 'gblur' in graph and warnings


def test_overlapping_music_dips_do_not_invert_or_restore_music():
    from src.script_video.audio import music_envelope
    plan = plan_for(music_accents=[{'at': 1, 'duration': 2, 'gain': .2}]*2)
    preview = synchronize(plan, 4, {'demo': 4})
    expression = music_envelope(plan, preview)
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
        'sine=frequency=220:duration=4:sample_rate=48000', '-af',
        f"volume='{expression}':eval=frame", '-f', 'f32le', '-'])
    audio = np.frombuffer(raw, dtype='<f4')
    section = audio[72000:81600]
    assert np.sqrt(np.mean(section**2)) < .01
    reference = np.sin(2*np.pi*220*np.arange(72000, 81600)/48000)
    assert float(np.dot(section, reference)) > 0


def test_maximum_focus_path_renders_and_retains_last_point(tmp_path):
    source = tmp_path/'many-points.mp4'
    command('ffmpeg', '-y', '-f', 'lavfi', '-i', 'color=white:s=320x180:r=30:d=1',
            '-c:v', 'libx264', str(source))
    points = [{'time': i/32, 'x': .5+.01*np.sin(i), 'width': .08} for i in range(32)]
    plan = plan_for(1, framing={'focus': points})
    preview = synchronize(plan, 1, {'demo': 1})
    render_shots(source, tmp_path, plan, preview, 'adaptive')
    assert (tmp_path/'scene-0000.mkv').is_file()


def test_visual_analysis_cancellation_terminates_waiting_decoder(tmp_path, monkeypatch):
    import threading
    import time
    from src.editor_document import run_render as real_run_render
    import sys
    import os
    pid_file = tmp_path/'decoder.pid'
    def waiting_decoder(command, directory, job_id, duration, *, should_cancel):
        script = 'import os,time; from pathlib import Path; Path('+repr(str(pid_file))+').write_text(str(os.getpid())); time.sleep(20)'
        return real_run_render([sys.executable, '-c', script], directory, job_id,
                               duration, should_cancel=should_cancel)
    monkeypatch.setattr('src.script_video.visual.run_render', waiting_decoder)
    cancel = threading.Event()
    timer = threading.Timer(.5, cancel.set)
    started = time.monotonic()
    timer.start()
    try:
        timing = synchronize(plan_for(), 4, {'demo': 4}).scenes[0]
        with pytest.raises(InterruptedError):
            measure(tmp_path/'source.mp4', timing, should_cancel=cancel.is_set)
    finally:
        timer.cancel()
        timer.join()
    assert time.monotonic()-started < 3
    assert pid_file.exists()
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


def test_visual_analysis_timeout_is_advisory(tmp_path, monkeypatch):
    monkeypatch.setattr('src.script_video.visual.ANALYSIS_TIMEOUT_SECONDS', -1)
    def timeout_decoder(*args, should_cancel, **kwargs):
        assert should_cancel()
        raise InterruptedError()
    monkeypatch.setattr('src.script_video.visual.run_render', timeout_decoder)
    timing = synchronize(plan_for(), 4, {'demo': 4}).scenes[0]
    result = measure(tmp_path/'source.mp4', timing)
    assert result['focus'] == []
    assert any('timed out' in w for w in result['warnings'])


@pytest.mark.asyncio
async def test_worker_cancellation_reaches_running_visual_analysis(tmp_path, monkeypatch):
    import threading
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from src.script_video.service import process
    from src.repositories.edit_transaction import TaskCancelled
    started = threading.Event()
    source = tmp_path/'source.mp4'
    source.touch()
    plan = plan_for()
    storage = SimpleNamespace(local_path=lambda _: tmp_path/'voice.wav')
    monkeypatch.setattr('src.script_video.service.MediaStorage', lambda: storage)
    monkeypatch.setattr('src.script_video.service.ffprobe_duration', lambda _: 4)
    def blocking_analysis(*args, should_cancel, **kwargs):
        import time
        started.set()
        end = time.monotonic()+3
        while time.monotonic() < end:
            if should_cancel():
                raise InterruptedError()
            time.sleep(.02)
        raise AssertionError('Cancellation monitor did not reach analysis')
    monkeypatch.setattr('src.script_video.service.measure', blocking_analysis)
    forbidden_render = MagicMock(side_effect=AssertionError('Rendering a cancelled job'))
    monkeypatch.setattr('src.script_video.service.render', forbidden_render)
    service = SimpleNamespace(
        db=AsyncMock(), config=SimpleNamespace(monetization_enabled=False, temp_dir=str(tmp_path)),
        task_repo=SimpleNamespace(update_task_status=AsyncMock(return_value=True),
                                  update_task_runtime_metadata=AsyncMock()),
        video_service=SimpleNamespace(resolve_stored_upload=AsyncMock(return_value=source)),
        _cleanup_source_video=MagicMock(),
    )
    async def should_cancel():
        return started.is_set()
    with pytest.raises(TaskCancelled):
        await process(service, {'id': 'demo', 'source_type': 'upload', 'source_url': 'upload://demo'},
                      {'plan': plan.model_dump(), 'captions': {}, 'voice': 'voice', 'audio_duration': 4,
                       'alignment': {'boundaries': [0, 4], 'warnings': [], 'words': []}},
                      should_cancel=should_cancel)
    assert started.is_set()
    forbidden_render.assert_not_called()
    service._cleanup_source_video.assert_called_once()


def test_detector_loads_offline_and_associates_competing_subjects():
    from src.script_video.tracking import Detector, Subject, SubjectTrack

    assert not Detector().detect(np.zeros((416, 416, 3), np.uint8), (0, 0, 416, 416))
    tracker = SubjectTrack()
    actor = Subject(0, .8, .2, .28, .2, .7)
    moving = Subject(0, .79, .22, .30, .2, .7)
    other = Subject(0, .83, .72, .80, .2, .7)
    tracker.region([actor], 0)
    region = tracker.region([other, moving], .5)
    assert tracker.previous == moving
    assert region['width'] == pytest.approx(.58)


def test_mixed_tracking_switches_layout_in_exported_pixels(tmp_path, monkeypatch):
    from src.script_video.tracking import Detector, Subject

    source = tmp_path/'actors.mp4'
    command('ffmpeg', '-y', '-f', 'lavfi', '-i',
            'color=blue:s=320x180:r=30:d=3,drawbox=x=67:y=0:w=24:h=180:c=red:t=fill',
            '-c:v', 'libx264', str(source))
    actor = Subject(0, .91, .21, .29, .1, .9)
    opposite = Subject(0, .9, .71, .8, .1, .9)
    frames = iter([[actor, opposite]]*2 + [[actor]]*4)
    monkeypatch.setattr(Detector, 'detect', lambda *args: next(frames))
    plan = plan_for(3)
    preview = synchronize(plan, 3, {'demo': 3})
    render_shots(source, tmp_path, plan, preview, 'adaptive')
    def center_color(at):
        return subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', str(at), '-i',
            str(tmp_path/'scene-0000.mkv'), '-vf', 'crop=8:8:(iw-8)/2:(ih-8)/2,scale=1:1',
            '-frames:v', '1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'])
    assert center_color(.3)[2] > 170
    assert center_color(2)[0] > 170


def test_repeated_visual_sequence_at_different_source_times_warns():
    from src.script_video.visual import repeated_scene_warning
    timing = synchronize(plan_for(), 4, {'demo': 4}).scenes[0]
    later = timing.model_copy(update={'id': 'replay', 'source_start': 20, 'source_end': 24})
    sequence = [(0xff << i*8, 70+i) for i in range(8)]
    assert repeated_scene_warning(later, sequence, [(timing, sequence)])
    assert not repeated_scene_warning(later, sequence[::-1], [(timing, sequence)])
