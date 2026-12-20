"""Contract, alignment and real FFmpeg regression tests (no hosted inference)."""
import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from src.script_video.schema import Plan, synchronize
from src.script_video.alignment import align, normalize


def make_plan(**overrides):
    values = {'scenes': [
        {'id': 'later', 'source_start': '00:04', 'source_end': 5, 'narration': 'The final move.'},
        {'id': 'earlier', 'source_start': 0, 'source_end': 1, 'narration': 'Back to the start!'},
        {'id': 'repeat', 'source_start': 4, 'source_end': 5, 'narration': 'The final move again.'},
    ]}
    values.update(overrides)
    return Plan.model_validate_json(json.dumps(values))


def recognition(plan):
    words, cursor = [], .1
    for scene in plan.scenes:
        for word in scene.narration.split():
            words.append({'text': word, 'start': cursor, 'end': cursor+.15})
            cursor += .2
        cursor += .1
    return words, cursor


def test_import_order_repeats_and_seconds():
    plan = make_plan()
    assert [s.source_start for s in plan.scenes] == [4, 0, 4]
    timing = synchronize(plan, 6, {s.id: 1.5 for s in plan.scenes})
    assert [t.id for t in timing.scenes] == ['later', 'earlier', 'repeat']
    assert timing.scenes[0].source_start == timing.scenes[2].source_start
    assert timing.duration == 4.5
    assert [t.carry for t in timing.scenes] == [0, 0, 0]
    assert [t.freeze for t in timing.scenes] == [0, 0, 0]
    assert [t.effective_speed for t in timing.scenes] == pytest.approx([2/3]*3)
    assert all(t.video_start == t.output_start for t in timing.scenes)
    assert sum(t.video_duration for t in timing.scenes) == timing.duration
    assert sum('retime video' in w for w in timing.warnings) == 3
    assert any('45–60s' in w for w in timing.warnings)
    assert any('repeats footage' in w for w in timing.warnings)


@pytest.mark.parametrize('bad', ['00:60', -1, True, 'NaN', '1:2'])
def test_invalid_timecodes(bad):
    with pytest.raises((ValidationError, ValueError)):
        make_plan(scenes=[{'id': 'x', 'source_start': bad, 'source_end': 4, 'narration': 'text'}])


def test_missing_audio_and_out_of_bounds():
    plan = make_plan()
    with pytest.raises(ValueError, match='missing aligned narration'):
        synchronize(plan, 6, {})
    with pytest.raises(ValueError, match='exceeds source'):
        synchronize(plan, 4, {s.id: 1 for s in plan.scenes})


def test_extension_then_video_retiming_never_shortens_voice():
    plan = make_plan(scenes=[{'id': 'x', 'source_start': 2, 'source_end': 3,
        'extend_start': 1, 'extend_end': 5, 'narration': 'long speech', 'pause_before': .5, 'pause_after': 1}])
    timing = synchronize(plan, 6, {'x': 5}).scenes[0]
    assert (timing.source_start, timing.source_end) == (1, 5)
    assert timing.duration == 6.5
    assert timing.freeze == 0
    assert timing.effective_speed == pytest.approx(4/6.5)
    assert timing.voice_start == .5


def test_full_track_alignment_preserves_pauses_and_corrects_script():
    plan = make_plan()
    words, duration = recognition(plan)
    words[1]['text'] = 'finel'
    result = align(plan, words, duration)
    assert result['boundaries'][0] == 0
    assert result['boundaries'][-1] == duration
    assert result['words'][1]['text'] == 'final'
    assert normalize('Ёлка, HELLO!') == 'елкаhello'
    assert result['confidence']['later'] > .75
    for boundary in result['boundaries']:
        assert not any(w['start'] < boundary < w['end'] for w in words)


def test_low_confidence_warning_and_no_speech_rejection():
    plan = make_plan(scenes=[{'id': 'x', 'source_start': 0, 'source_end': 1, 'narration': 'Entirely different sentence'}])
    result = align(plan, [{'text': 'unrelated', 'start': .1, 'end': .5}], 1)
    assert result['warnings']
    with pytest.raises(ValueError, match='No timed speech'):
        align(plan, [], 1)


def test_explicit_pauses_only_and_shorter_video_fit():
    plan = make_plan()
    words, duration = recognition(plan)
    aligned = align(plan, words, duration)
    timing = synchronize(plan, 6, {s.id: aligned['boundaries'][i+1]-aligned['boundaries'][i] for i,s in enumerate(plan.scenes)})
    assert timing.duration == pytest.approx(duration)
    assert timing.scenes[0].duration < 1
    assert timing.scenes[0].freeze == pytest.approx(0)


def test_whisper_is_local_and_has_word_timestamps(monkeypatch, tmp_path):
    from src.script_video.alignment import whisper_words
    model = MagicMock()
    model.transcribe.return_value = {'segments': [{'words': [{'word': 'hello', 'start': 0, 'end': 1}]}]}
    monkeypatch.setattr('src.media.transcription._get_whisper_model', lambda name: model)
    result = whisper_words(tmp_path/'voice.wav', make_plan(), 'base')
    assert result == [{'text': 'hello', 'start': 0, 'end': 1}]
    assert model.transcribe.call_args.kwargs['word_timestamps'] is True
    assert 'final move' in model.transcribe.call_args.kwargs['initial_prompt']


def command(*args):
    subprocess.run(args, check=True, capture_output=True)


def test_real_ffmpeg_assembly(tmp_path):
    from src.script_video.render import render
    from src.media.ffmpeg import ffprobe_duration
    source, voice = tmp_path/'source.mp4', tmp_path/'voice.wav'
    # Distinct colors prove JSON order and a repeated source span in the actual encoded frames.
    command('ffmpeg', '-y', '-f', 'lavfi', '-i', 'color=red:s=320x180:r=30:d=2',
            '-f', 'lavfi', '-i', 'color=blue:s=320x180:r=30:d=4',
            '-filter_complex', '[0:v][1:v]concat=n=2:v=1:a=0[v]', '-map', '[v]', '-c:v', 'libx264', str(source))
    plan = make_plan()
    words, duration = recognition(plan)
    command('ffmpeg', '-y', '-f', 'lavfi', '-i', f'sine=frequency=440:duration={duration}:sample_rate=48000', str(voice))
    aligned = align(plan, words, duration)
    preview = synchronize(plan, ffprobe_duration(source), {s.id: aligned['boundaries'][i+1]-aligned['boundaries'][i] for i,s in enumerate(plan.scenes)})
    output = render(source, voice, None, tmp_path/'render', plan, preview, aligned, {'enabled': True})
    probe = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(output)]))
    video = next(s for s in probe['streams'] if s['codec_type'] == 'video')
    audio = next(s for s in probe['streams'] if s['codec_type'] == 'audio')
    assert (video['width'], video['height'], video['codec_name'], audio['codec_name']) == (1080, 1920, 'h264', 'aac')
    assert ffprobe_duration(output) == pytest.approx(duration, abs=.08)
    # Caption-free master avoids text pixels when measuring source-frame colors.
    master = tmp_path/'render'/'clean.mp4'
    for index, timing in enumerate(preview.scenes):
        pixel = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', str(timing.output_start+.2),
            '-i', str(master), '-vf', 'scale=1:1', '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'])
        r,g,b = pixel[:3]
        assert (b > r) if index != 1 else (r > b)
    # No samples dropped or artificial gaps inserted in the narrator-only master.
    assert ffprobe_duration(tmp_path/'render'/'narrator.wav') == pytest.approx(duration, abs=.002)
    assert output.with_suffix('.montage.mp4').exists()
    assert output.with_suffix('.source_map.json').exists()


def test_fractional_scene_boundaries_do_not_accumulate_frame_drift(tmp_path):
    from src.script_video.render import render
    source, voice = tmp_path/'source.mp4', tmp_path/'voice.wav'
    command('ffmpeg', '-y', '-f', 'lavfi', '-i', 'color=red:s=160x90:r=30:d=1',
            '-f', 'lavfi', '-i', 'color=blue:s=160x90:r=30:d=1',
            '-filter_complex', '[0:v][1:v]concat=n=2:v=1:a=0[v]', '-map', '[v]', '-c:v', 'libx264', str(source))
    scenes = [{'id': str(i), 'source_start': i%2, 'source_end': i%2+.11, 'narration': f'scene{i}'} for i in range(12)]
    plan = make_plan(scenes=scenes)
    recognized = [{'text': f'scene{i}', 'start': i*.11+.01, 'end': i*.11+.08} for i in range(12)]
    aligned = align(plan, recognized, 1.32)
    boundaries = aligned['boundaries']
    preview = synchronize(plan, 2, {s.id: boundaries[i+1]-boundaries[i] for i,s in enumerate(plan.scenes)})
    command('ffmpeg', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1.32', str(voice))
    render(source, voice, None, tmp_path/'render', plan, preview, aligned, {'enabled': False})
    for i, timing in enumerate(preview.scenes):
        pixel = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', str(timing.output_start+.055),
            '-i', str(tmp_path/'render'/'clean.mp4'), '-vf', 'scale=1:1', '-frames:v', '1',
            '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'])
        assert len(pixel) >= 3
        assert (pixel[0] > pixel[2]) if i%2 == 0 else (pixel[2] > pixel[0])


def test_speech_carries_into_next_shot_without_cutting_or_inserting_silence(tmp_path):
    from src.script_video.render import render
    from src.media.ffmpeg import ffprobe_duration
    plan = make_plan(scenes=[
        {'id': 'a', 'source_start': 0, 'source_end': .5, 'voice_carry': .2, 'narration': 'First long phrase'},
        {'id': 'b', 'source_start': 1, 'source_end': 4, 'narration': 'Second phrase'},
    ])
    aligned = align(plan, [
        {'text': 'First', 'start': .1, 'end': .4}, {'text': 'long', 'start': .4, 'end': .8},
        {'text': 'phrase', 'start': .8, 'end': 1.1}, {'text': 'Second', 'start': 1.2, 'end': 1.5},
        {'text': 'phrase', 'start': 1.5, 'end': 1.8},
    ], 2)
    boundaries = aligned['boundaries']
    preview = synchronize(plan, 4, {s.id: boundaries[i+1]-boundaries[i] for i,s in enumerate(plan.scenes)})
    assert preview.scenes[0].carry == pytest.approx(.2)
    assert preview.scenes[1].video_start == pytest.approx(.95)
    assert preview.scenes[1].output_start == pytest.approx(1.15)
    assert preview.scenes[1].video_duration == pytest.approx(1.05)
    assert all(s.freeze == 0 for s in preview.scenes)
    source, voice = tmp_path/'source.mp4', tmp_path/'voice.wav'
    command('ffmpeg', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=30:duration=4',
            '-c:v', 'libx264', str(source))
    command('ffmpeg', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2', str(voice))
    render(source, voice, None, tmp_path/'render', plan, preview, aligned, {'enabled': False})
    assert ffprobe_duration(tmp_path/'render'/'narrator.wav') == pytest.approx(2, abs=.002)


def test_distant_source_windows_are_seeked_individually_before_decoding(monkeypatch, tmp_path):
    from src.script_video.render import render_shots
    plan = make_plan(scenes=[
        {'id': 'late', 'source_start': 2500, 'source_end': 2501, 'narration': 'Late'},
        {'id': 'early', 'source_start': 50, 'source_end': 51, 'narration': 'Early'},
        {'id': 'repeat', 'source_start': 2500, 'source_end': 2501, 'narration': 'Again'},
    ])
    preview = synchronize(plan, 2600, {s.id: 1 for s in plan.scenes})
    commands, progress = [], []
    monkeypatch.setattr('src.script_video.render.ffprobe_has_audio', lambda path: True)
    monkeypatch.setattr('src.script_video.render.run_render', lambda command, *args, **kwargs: commands.append(command))
    monkeypatch.setattr('src.script_video.render.measure', lambda *args, **kwargs:
                        {'brightness': .5, 'contrast': .5, 'focus': [], 'warnings': []})
    monkeypatch.setattr('src.script_video.visual.ffprobe_video_size', lambda path: (1920, 1080))
    manifest = render_shots(tmp_path/'long-source.mp4', tmp_path, plan, preview, 'cover',
                            on_progress=lambda done, total: progress.append((done, total)))
    assert len(commands) == 3
    for command, start in zip(commands, [2500, 50, 2500]):
        # -ss/-t must bound the decoder INPUT; output-only trimming still buffers the long source.
        assert command.index('-ss') < command.index('-i')
        assert command.index('-t') < command.index('-i')
        assert float(command[command.index('-ss')+1]) == start
        assert float(command[command.index('-t')+1]) == 1
        graph = command[command.index('-filter_complex')+1]
        assert graph.count('[0:v]') == 1
        assert 'concat=' not in graph
    assert progress == [(1,3), (2,3), (3,3)]
    assert [line for line in manifest.read_text().splitlines() if line.startswith('file')] == [
        "file 'scene-0000.mkv'", "file 'scene-0001.mkv'", "file 'scene-0002.mkv'"]


def test_many_short_source_scenes_stay_with_their_own_narration_without_frozen_tail():
    # The reported 19-scene case previously accumulated a 17-second frozen ending.
    plan = make_plan(scenes=[{'id': str(i), 'source_start': i*10, 'source_end': i*10+4,
                              'narration': f'Scene {i}'} for i in range(19)])
    preview = synchronize(plan, 200, {str(i): 6 for i in range(19)})
    assert preview.duration == 114
    for i, scene in enumerate(preview.scenes):
        assert scene.video_start == scene.output_start == i*6
        assert scene.source_end-scene.source_start == 4
        assert scene.effective_speed == pytest.approx(2/3)
        assert scene.video_duration == scene.duration == 6
        assert scene.freeze == scene.carry == 0


def test_short_voice_keeps_the_complete_selected_source_action():
    plan = make_plan(scenes=[{'id': 'action', 'source_start': 10, 'source_end': 16, 'narration': 'Action'}])
    timing = synchronize(plan, 20, {'action': 3}).scenes[0]
    assert (timing.source_start, timing.source_end) == (10, 16)
    assert timing.effective_speed == 2
    assert timing.video_duration == 3


def test_impossible_sync_requires_more_footage_instead_of_freezing_or_skipping_scenes():
    plan = make_plan(scenes=[{'id': 'action', 'source_start': 10, 'source_end': 11, 'narration': 'Long voice'}])
    with pytest.raises(ValueError, match='Supply more suitable footage'):
        synchronize(plan, 20, {'action': 20})


def test_explicit_carry_is_bounded_and_does_not_accumulate():
    plan = make_plan(scenes=[{'id': str(i), 'source_start': i*10, 'source_end': i*10+4,
                              'voice_carry': .2 if i < 18 else 0, 'narration': f'Scene {i}'} for i in range(19)])
    preview = synchronize(plan, 200, {str(i): 6 for i in range(19)})
    assert max(abs(t.video_start-t.output_start) for t in preview.scenes) <= .200001
    assert sum(t.video_duration for t in preview.scenes) == pytest.approx(preview.duration)
    assert preview.scenes[-1].freeze == 0


def test_gameplay_framing_keeps_action_at_both_sides_of_the_source(tmp_path):
    from src.script_video.render import render_shots
    source = tmp_path/'sides.mp4'
    command('ffmpeg', '-y', '-f', 'lavfi', '-i',
            'color=black:s=320x180:r=30:d=1,drawbox=x=0:y=0:w=100:h=ih:c=red:t=fill,drawbox=x=220:y=0:w=100:h=ih:c=blue:t=fill',
            '-c:v', 'libx264', str(source))
    plan = make_plan(scenes=[{'id': 'wide', 'source_start': 0, 'source_end': 1, 'narration': 'Two people'}])
    preview = synchronize(plan, 1, {'wide': 1})
    render_shots(source, tmp_path, plan, preview, 'contain')
    for x, channel in [(40, 0), (1030, 2)]:
        pixel = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', '0.5', '-i', str(tmp_path/'scene-0000.mkv'),
            '-vf', f'crop=2:2:{x}:960,scale=1:1', '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'])
        assert pixel[channel] > 180
        assert pixel[2-channel] < 60


def test_render_retimes_complete_action_instead_of_trimming_away_its_ending(tmp_path):
    from src.script_video.render import render_shots
    source = tmp_path/'action.mp4'
    command('ffmpeg', '-y', '-f', 'lavfi', '-i', 'color=red:s=160x90:r=30:d=1',
            '-f', 'lavfi', '-i', 'color=blue:s=160x90:r=30:d=1',
            '-filter_complex', '[0:v][1:v]concat=n=2:v=1:a=0[v]', '-map', '[v]', '-c:v', 'libx264', str(source))
    plan = make_plan(scenes=[{'id': 'action', 'source_start': 0, 'source_end': 2, 'narration': 'Action ending'}])
    preview = synchronize(plan, 2, {'action': 1})
    render_shots(source, tmp_path, plan, preview, 'cover')
    pixel = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', '0.8', '-i', str(tmp_path/'scene-0000.mkv'),
        '-vf', 'scale=1:1', '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'])
    assert pixel[2] > pixel[0]


def test_original_dialogue_scenes_do_not_consume_or_drop_narrator_words():
    plan = make_plan(scenes=[
        {'id': 'intro', 'source_start': 0, 'source_end': 1, 'narration': '', 'voice_file': None},
        {'id': 'a', 'source_start': 1, 'source_end': 2, 'narration': 'First'},
        {'id': 'dialogue', 'source_start': 2, 'source_end': 4, 'narration': '', 'voice_file': None},
        {'id': 'b', 'source_start': 4, 'source_end': 5, 'narration': 'Second'},
        {'id': 'outro', 'source_start': 5, 'source_end': 6, 'narration': '', 'voice_file': None},
    ])
    result = align(plan, [{'text': 'First', 'start': .1, 'end': .6}, {'text': 'Second', 'start': 1.1, 'end': 1.6}], 2)
    assert result['boundaries'] == pytest.approx([0, 0, .85, .85, 2, 2])
    assert [w['text'] for w in result['words']] == ['First', 'Second']
    assert {w['scene_id'] for w in result['words']} == {'a', 'b'}
    bounds = result['boundaries']
    preview = synchronize(plan, 6, {s.id: bounds[i+1]-bounds[i] for i,s in enumerate(plan.scenes)})
    assert preview.duration == 6
    assert sum(t.audio_duration for t in preview.scenes) == pytest.approx(2)
    assert [preview.scenes[i].duration for i in (0,2,4)] == [1,2,1]
    assert all(t.output_start == t.video_start and t.freeze == 0 for t in preview.scenes)


def test_real_ffmpeg_preserves_original_dialogue_between_narrated_scenes(tmp_path):
    import numpy as np
    from src.script_video.render import render
    from src.media.ffmpeg import ffprobe_duration
    source, voice = tmp_path/'source.mp4', tmp_path/'voice.wav'
    command('ffmpeg', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=30:duration=3',
            '-f', 'lavfi', '-i', 'sine=frequency=880:duration=3:sample_rate=48000',
            '-c:v', 'libx264', '-c:a', 'aac', str(source))
    command('ffmpeg', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2:sample_rate=48000', str(voice))
    plan = make_plan(scenes=[
        {'id': 'a', 'source_start': 0, 'source_end': 1, 'narration': 'First', 'game_volume': 0},
        {'id': 'dialogue', 'source_start': 1, 'source_end': 2, 'narration': '', 'game_volume': 1},
        {'id': 'b', 'source_start': 2, 'source_end': 3, 'narration': 'Second', 'game_volume': 0},
    ])
    result = align(plan, [{'text': 'First', 'start': .1, 'end': .6}, {'text': 'Second', 'start': 1.1, 'end': 1.6}], 2)
    b = result['boundaries']
    preview = synchronize(plan, 3, {s.id: b[i+1]-b[i] for i,s in enumerate(plan.scenes)})
    render(source, voice, None, tmp_path/'render', plan, preview, result, {'enabled': True})
    # Captions must disappear during the original-dialogue scene.
    from src.editor_document import EditDocument, write_ass
    sidecar = json.loads((tmp_path/'render'/'export-script.source_map.json').read_text())
    ass = tmp_path/'captions-check.ass'
    write_ass(ass, EditDocument.model_validate(sidecar['montage']['document']), 1080, 1920)
    events = [line for line in ass.read_text().splitlines() if line.startswith('Dialogue:')]
    def seconds_from_ass(value):
        hours, minutes, seconds = value.split(':')
        return int(hours)*3600+int(minutes)*60+float(seconds)
    for event in events:
        fields = event.split(',')
        start, end = seconds_from_ass(fields[1]), seconds_from_ass(fields[2])
        assert end <= .85 or start >= 1.85
    narrator = tmp_path/'render'/'narrator.wav'
    assert ffprobe_duration(narrator) == pytest.approx(3, abs=.002)
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(narrator), '-ac', '1', '-ar', '48000', '-f', 'f32le', '-'])
    samples = np.frombuffer(raw, dtype='<f4')
    assert np.abs(samples[int(.9*48000):int(1.8*48000)]).max() == 0
    assert np.abs(samples[:int(.8*48000)]).mean() > .01
    assert np.abs(samples[int(2*48000):]).mean() > .01
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', '1.0', '-t', '0.5',
        '-i', str(tmp_path/'render'/'clean.mp4'), '-ac', '1', '-ar', '48000', '-f', 'f32le', '-'])
    frequencies = np.fft.rfftfreq(len(raw)//4, 1/48000)
    peak = frequencies[np.abs(np.fft.rfft(np.frombuffer(raw, dtype='<f4'))).argmax()]
    assert peak == pytest.approx(880, abs=5)
