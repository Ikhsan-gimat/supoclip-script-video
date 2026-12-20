"""Compile validated instructions to FFmpeg; all paths come from a local allowlist."""
from __future__ import annotations
import json
import subprocess
from pathlib import Path
from ..editor_document import EditDocument, mapped_words, run_render
from ..clip_editor import _escape_filter_path, _ffprobe_size
from .schema import MontagePlan

ASSETS = Path(__file__).parent / 'assets'


def library() -> dict:
    result = {}
    for item in json.loads((ASSETS/'manifest.json').read_text()):
        path = (ASSETS/item['file']).resolve()
        if not path.is_relative_to(ASSETS.resolve()) or not path.is_file():
            raise ValueError('Montage asset is missing or outside the library')
        if item['kind'] not in {'image', 'sound'} or item['id'] in result:
            raise ValueError('Invalid montage library entry')
        result[item['id']] = {**item, 'path': path}
    return result


def project_words(plan: MontagePlan, words: list[dict]) -> list[dict]:
    """Reuse editor cuts/repeats, then apply exactly the same rate and freeze as audio."""
    output, cursor = [], 0.0
    for index, shot in enumerate(plan.shots):
        previous_bridge = plan.shots[index-1].audio_bridge if index else 0
        audio_start = shot.start + previous_bridge
        audio_end = shot.end + shot.audio_bridge
        doc = EditDocument.model_validate({
            'segments': [{'id': str(index), 'start': audio_start, 'end': audio_end}],
            'words': [{**w, 'id': str(i)} for i, w in enumerate(words)],
        })
        for word in mapped_words(doc):
            output.append({**word, 'id': f'{index}-{word["id"]}',
                           'start': cursor+word['start']/shot.speed,
                           'end': cursor+word['end']/shot.speed})
        cursor += (audio_end-audio_start)/shot.speed+shot.freeze
    return output


def render_clean(source: Path, destination: Path, plan: MontagePlan, *, should_cancel=None):
    assets = library()
    width, height = _ffprobe_size(source)
    duration = float(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','csv=p=0',str(source)]))
    plan.validate_source(duration, set(assets), 600)
    audio = bool(subprocess.check_output(['ffprobe','-v','error','-select_streams','a:0','-show_entries','stream=index','-of','csv=p=0',str(source)]).strip())
    filters, video_joins, audio_joins = [], [], []
    for i, shot in enumerate(plan.shots):
        previous_bridge = plan.shots[i-1].audio_bridge if i else 0
        audio_start = shot.start + previous_bridge
        audio_end = shot.end + shot.audio_bridge
        audio_duration = (audio_end-audio_start)/shot.speed+shot.freeze
        frames = max(1, round(shot.duration*30)-1)
        zoom = f'{shot.zoom_start}+({shot.zoom_end}-{shot.zoom_start})*min(on/{frames},1)'
        filters.append(f"[0:v]trim=start={shot.start}:end={shot.end},setpts=(PTS-STARTPTS)/{shot.speed},fps=30,tpad=stop_mode=clone:stop_duration={shot.freeze},zoompan=z='{zoom}':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=1:s={width}x{height}:fps=30,trim=duration={shot.duration},setsar=1[v{i}]")
        if audio:
            af = f'[0:a]atrim=start={audio_start}:end={audio_end},asetpts=PTS-STARTPTS,atempo={shot.speed},apad=pad_dur={shot.freeze},atrim=duration={audio_duration}'
        else:
            af = f'anullsrc=r=48000:cl=stereo,atrim=duration={audio_duration}'
        filters.append(f'{af},aresample=48000,aformat=channel_layouts=stereo[a{i}]')
        video_joins.append(f'[v{i}]')
        audio_joins.append(f'[a{i}]')
    filters.append(''.join(video_joins)+f'concat=n={len(plan.shots)}:v=1:a=0[vbase]')
    filters.append(''.join(audio_joins)+f'concat=n={len(plan.shots)}:v=0:a=1[abase]')
    command = ['ffmpeg','-y','-i',str(source)]
    video, sounds, extra_index = '[vbase]', [], 1
    text_files = []
    try:
        for i, accent in enumerate(plan.accents):
            end = accent.start+accent.duration
            if accent.asset:
                asset = assets[accent.asset]
                command += (['-loop','1'] if asset['kind']=='image' else [])+['-i',str(asset['path'])]
                if asset['kind']=='image':
                    size=max(32,round(min(width,height)*.22)//2*2)
                    filters.append(f'[{extra_index}:v]scale={size}:{size},format=rgba[card{i}]')
                    filters.append(f"{video}[card{i}]overlay=x=W-w-24:y=H*0.2:enable='between(t,{accent.start},{end})':eof_action=pass[vfx{i}]")
                    video=f'[vfx{i}]'
                else:
                    filters.append(f'[{extra_index}:a]atrim=duration={accent.duration},asetpts=PTS-STARTPTS,volume=0.35,adelay={round(accent.start*1000)}:all=1[sfx{i}]')
                    sounds.append(f'[sfx{i}]')
                extra_index+=1
            if accent.text.strip():
                path=destination.parent/f'{destination.stem}-joke-{i}.txt'
                path.write_text(accent.text.replace('\n',' '),encoding='utf-8'); text_files.append(path)
                filters.append(f"{video}drawtext=textfile={_escape_filter_path(path)}:expansion=none:fontsize={max(18,round(width*.038))}:fontcolor=white:box=1:boxcolor=black@0.7:boxborderw=12:x=(w-tw)/2:y=h*0.3:enable='between(t,{accent.start},{end})'[text{i}]")
                video=f'[text{i}]'
        audio_label='[abase]'
        if sounds:
            filters.append('[abase]'+''.join(sounds)+f'amix=inputs={len(sounds)+1}:duration=first:normalize=0,alimiter=limit=0.95[aout]')
            audio_label='[aout]'
        command += ['-filter_complex',';'.join(filters),'-map',video,'-map',audio_label,'-c:v','libx264','-preset','fast','-crf','18','-pix_fmt','yuv420p','-c:a','aac','-ar','48000','-t',str(plan.duration),'-movflags','+faststart',str(destination)]
        run_render(command,destination.parent,'montage',plan.duration,should_cancel=should_cancel)
    finally:
        for path in text_files: path.unlink(missing_ok=True)
