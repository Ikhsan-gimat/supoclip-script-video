"""Render deterministic gameplay cuts, continuous voice, and the existing editor captions."""
import math
import shutil
from pathlib import Path
from ..editor_document import EditDocument, atomic_json, run_render, write_ass
from ..clip_source_map import clip_source_map_path
from ..media.ffmpeg import ffprobe_has_audio, ffmpeg_escape_filter_path
from .schema import Plan, Preview
from .visual import measure, geometry, needs_tracker
from .audio import materialize_effect, music_envelope
from .alignment import normalize


def tempo_filters(speed: float) -> str:
    factors = []
    while speed < .5:
        factors.append(.5)
        speed /= .5
    while speed > 2:
        factors.append(2)
        speed /= 2
    factors.append(speed)
    return ','.join(f'atempo={factor}' for factor in factors)


def render_shots(source: Path, directory: Path, plan: Plan, preview: Preview, fit: str,
                 *, should_cancel=None, on_progress=None, analyses=None) -> Path:
    """Seek and render one bounded source window at a time.

    A shared decoded source feeding distant trim branches makes FFmpeg buffer
    earlier scenes while later branches seek minutes ahead. Never build that graph.
    """
    has_game = ffprobe_has_audio(source)
    manifest = directory/'shots.ffconcat'
    entries = ['ffconcat version 1.0']
    for i, (scene, timing) in enumerate(zip(plan.scenes, preview.scenes)):
        frames = math.ceil((timing.video_start+timing.video_duration)*30-1e-8) - math.ceil(timing.video_start*30-1e-8)
        duration = frames/30
        source_span = timing.source_end-timing.source_start
        video = (f'[0:v]trim=duration={source_span},setpts=(PTS-STARTPTS)/{timing.effective_speed},fps=30')
        analysis = analyses[i] if analyses is not None else measure(source, timing, track=needs_tracker(scene, fit), should_cancel=should_cancel)
        framing, _ = geometry(source, scene, timing, fit, analysis)
        video += framing
        video += (f',setsar=1,tpad=stop_mode=clone:stop_duration={timing.freeze+2/30},'
                  f'trim=end_frame={frames},setpts=PTS-STARTPTS[v]')
        audio = (
            f'[0:a]atrim=duration={source_span},asetpts=PTS-STARTPTS,{tempo_filters(timing.effective_speed)},'
            f'volume={scene.game_volume},aresample=48000,aformat=channel_layouts=stereo,apad,atrim=duration={duration}[a]'
            if has_game else f'anullsrc=r=48000:cl=stereo,atrim=duration={duration}[a]'
        )
        shot = directory/f'scene-{i:04d}.mkv'
        command = ['ffmpeg', '-y', '-threads', '2', '-ss', str(timing.source_start),
                   '-t', str(source_span), '-i', str(source), '-filter_complex_threads', '1',
                   '-filter_complex', video+';'+audio, '-map', '[v]', '-map', '[a]',
                   '-c:v', 'libx264', '-threads', '2', '-preset', 'fast', '-crf', '16',
                   '-pix_fmt', 'yuv420p', '-c:a', 'pcm_s16le', '-ar', '48000', str(shot)]
        run_render(command, directory, f'script-scene-{i}', duration, should_cancel=should_cancel)
        entries += [f"file '{shot.name}'", f'duration {duration:.9f}']
        if on_progress:
            on_progress(i+1, len(plan.scenes))
    manifest.write_text('\n'.join(entries)+'\n', encoding='utf-8')
    return manifest


def render(source: Path, voice: Path, music: Path | None, directory: Path,
           plan: Plan, preview: Preview, alignment: dict, captions: dict, *, should_cancel=None,
           fit='cover', on_progress=None, analyses=None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    shots = render_shots(source, directory, plan, preview, fit,
                         should_cancel=should_cancel, on_progress=on_progress, analyses=analyses)
    inputs = ['ffmpeg', '-y', '-f', 'concat', '-safe', '0', '-i', str(shots), '-i', str(voice)]
    if music:
        inputs += ['-stream_loop', '-1', '-i', str(music)]
    effects = []
    for scene, timing in zip(plan.scenes, preview.scenes):
        for effect in scene.sound_effects:
            effects.append((len(effects)+(3 if music else 2), effect, timing.video_start+effect.at))
            inputs += ['-i', str(materialize_effect(effect.name, directory))]
    filters, speech = [], []
    boundaries = alignment['boundaries']
    for i, (scene, timing) in enumerate(zip(plan.scenes, preview.scenes)):
        if not scene.narration.strip():
            filters.append(f'anullsrc=r=48000:cl=stereo,atrim=duration={timing.duration}[s{i}]')
        else:
            filters.append(f'[1:a]atrim=start={boundaries[i]}:end={boundaries[i+1]},asetpts=PTS-STARTPTS,'
                           f'volume={scene.voice_volume},aresample=48000,aformat=channel_layouts=stereo,'
                           f'adelay={timing.voice_start*1000:.6f}:all=1,apad,atrim=duration={timing.duration}[s{i}]')
        speech.append(f'[s{i}]')
    filters += [''.join(speech)+f'concat=n={len(plan.scenes)}:v=0:a=1[s]',
                '[s]asetnsamples=n=1024:p=0,asplit=4[voice_mix][voice_clean][duck_music][duck_game]']
    clean_voice = directory/'narrator.wav'
    # Optional game ducking follows the assembled voice, including explicit pauses.
    game_gain = '1'
    for scene, timing in zip(plan.scenes, preview.scenes):
        if scene.duck_game_audio:
            ramp = min(.15, timing.video_duration/2)
            game_gain += (f'-0.65*max(0,min(1,min((t-{timing.video_start})/{ramp},'
                          f'({timing.video_start+timing.video_duration}-t)/{ramp})))')
    if any(s.duck_game_audio for s in plan.scenes):
        # A compressor with a scene-dependent wet amount avoids abrupt gain steps.
        filters += ['[0:a]asetnsamples=n=1024:p=0,asplit=2[game_dry][game_in]',
                        '[game_in][duck_game]sidechaincompress=threshold=0.025:ratio=6:attack=20:release=350[game_duck]',
                        f"[game_dry]volume='{game_gain}':eval=frame[gd]",
                        f"[game_duck]volume='1-({game_gain})':eval=frame[gw]",
                        '[gd][gw]amix=inputs=2:normalize=0:duration=first[game_base]']
    else:
        filters += ['[duck_game]anullsink', '[0:a]anull[game_base]']
    mix = '[game_base][voice_mix]'
    if music:
        filters.append(f"[2:a]aresample=48000,aformat=channel_layouts=stereo,asetnsamples=n=1024:p=0,"
                       f"volume='{plan.music_volume}*({music_envelope(plan, preview)})':eval=frame,"
                       f'atrim=duration={preview.duration},asetpts=PTS-STARTPTS,'
                       f'afade=t=in:d=0.3,afade=t=out:st={max(0,preview.duration-.5)}:d=0.5[music_base]')
        if plan.music_ducking:
            filters.append('[music_base][duck_music]sidechaincompress=threshold=0.02:ratio=8:attack=20:release=450[m]')
        else:
            filters += ['[duck_music]anullsink', '[music_base]anull[m]']
        mix += '[m]'
    else:
        filters.append('[duck_music]anullsink')
    for index, (input_index, effect, at) in enumerate(effects):
        filters.append(f'[{input_index}:a]volume={effect.volume},aresample=48000,'
                       f'adelay={at*1000:.6f}:all=1[e{index}]')
        mix += f'[e{index}]'
    filters.append(mix+f'amix=inputs={(3 if music else 2)+len(effects)}:duration=longest:normalize=0,alimiter=limit=0.95:latency=1[a]')
    command = inputs + ['-filter_complex_threads', '1', '-filter_complex', ';'.join(filters),
                        '-map', '0:v:0', '-map', '[a]', '-c:v', 'copy',
                        '-c:a', 'aac', '-b:a', '256k', '-ar', '48000', '-t', str(preview.duration),
                        '-movflags', '+faststart', str(directory/'clean.mp4'),
                        '-map', '[voice_clean]', '-c:a', 'pcm_s16le', str(clean_voice)]
    run_render(command, directory, 'script-master', preview.duration, should_cancel=should_cancel)
    words = []
    timings = {t.id: (i, t) for i, t in enumerate(preview.scenes)}
    for index, word in enumerate(alignment['words']):
        i, timing = timings[word['scene_id']]
        offset = timing.output_start + timing.voice_start - boundaries[i]
        words.append({'id': f'script-scene:{i}:{index}', 'text': word['text'],
                      'highlight': normalize(word['text']) in {normalize(k) for k in plan.scenes[i].keywords},
                      'start': max(timing.output_start, word['start']+offset),
                      'end': min(timing.output_start+timing.duration, word['end']+offset)})
    # Video frames are discrete; round export UP and pad the master to avoid cutting final audio.
    duration = math.ceil(preview.duration*30)/30
    document = EditDocument.model_validate({
        'segments': [{'id': 'script', 'start': 0, 'end': duration}], 'words': words,
        'captions': captions, 'framing': {'aspect': 'vertical', 'fit': 'cover', 'panels': 'off'},
    }).validate_duration(duration)
    # Reuse the exact caption generator, with a stream-copied audio mix and a
    # high quality final video encode. Shared editor/other modes are unchanged.
    ass = directory/'script.ass'
    write_ass(ass, document, 1080, 1920)
    fonts = Path(__file__).resolve().parents[2]/'fonts'
    command = ['ffmpeg', '-y', '-threads', '2', '-i', str(directory/'clean.mp4'),
               '-vf', f'ass=filename={ffmpeg_escape_filter_path(ass)}:fontsdir={ffmpeg_escape_filter_path(fonts)},fps=30,setsar=1',
               '-c:v', 'libx264', '-threads', '2', '-preset', 'fast', '-crf', '17',
               '-profile:v', 'high', '-level:v', '4.1', '-maxrate', '16M', '-bufsize', '32M',
               '-pix_fmt', 'yuv420p', '-c:a', 'copy', '-movflags', '+faststart',
               '-t', str(duration), str(directory/'export-script.mp4')]
    run_render(command, directory, 'script-export', duration, should_cancel=should_cancel)
    path = directory/'export-script.mp4'
    # Existing editor initialization reads this editable clean master and caption document.
    shutil.copyfile(directory/'clean.mp4', path.with_suffix('.montage.mp4'))
    atomic_json(clip_source_map_path(path), {'montage': {
        'document': document.model_dump(), 'plan': plan.model_dump(), 'mode': 'script-to-video',
    }})
    return path
