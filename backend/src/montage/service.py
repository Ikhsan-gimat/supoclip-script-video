"""Generate a caption-free montage master and reuse the existing editor renderer."""
import json
import shutil
import subprocess
import tempfile
import re
import logging
from pathlib import Path
from ..editor_document import EditDocument, atomic_json, render_document
from ..clip_source_map import clip_source_map_path
from ..utils.async_helpers import run_in_thread
from .director import direct
from .render import project_words, render_clean
from .render import library
from .quality import critique, render_review, technical_review
from .schema import MontagePlan

logger = logging.getLogger(__name__)


async def montage_clip_or_keep_base(
    path: Path,
    words: list[dict],
    style: dict,
    hook: str | None,
    maximum: float,
    fallback_text: str,
    *,
    story_skill: str | None = None,
    montage_mode: str = "story",
) -> str:
    """Apply the optional detail edit without discarding a valid base render."""
    return await montage_clip(
            path,
            words,
            style,
            hook,
            maximum,
            story_skill=story_skill,
            montage_mode=montage_mode,
        )


async def montage_clip(path: Path, words: list[dict], style: dict, hook: str | None, maximum: float, *, story_skill: str | None = None, montage_mode: str = "story"):
    # Disabled hook titles are represented by None in the existing video service.
    hook = hook or ''
    duration=float(await run_in_thread(subprocess.check_output,['ffprobe','-v','error','-show_entries','format=duration','-of','csv=p=0',str(path)]))
    words=[{'text':w['text'][:120],'start':max(0,w['start']),'end':min(duration,w['end'])} for w in words if w['end']>0 and w['start']<duration and w['end']>w['start']]
    if not words:
        raise ValueError('AI Montage needs timed transcript words')
    from ..ai import _is_transient_model_error
    try:
        plan,stats=await direct(path,words,duration,maximum,story_skill=story_skill,montage_mode=montage_mode)
    except Exception as error:
        if not _is_transient_model_error(error):
            raise
        logger.warning('AI Montage director temporarily unavailable; preserving selection and captions (%s)', type(error).__name__)
        plan = MontagePlan.model_validate({
            'rationale': 'Preserve the selected episode while the director is unavailable',
            'shots': [{'start': 0, 'end': duration, 'reason': 'Keep the complete selected episode'}],
        }).validate_source(duration, set(library()), maximum)
        stats = {'degraded': True, 'director_unavailable': type(error).__name__}
    speech = ' '.join(word['text'] for word in words)
    cyrillic = len(re.findall('[А-Яа-яЁё]', speech)) > len(re.findall('[A-Za-z]', speech))
    def wrong_language(value: str) -> bool:
        return cyrillic and len(re.findall('[A-Za-z]', value)) > len(re.findall('[А-Яа-яЁё]', value))
    if wrong_language(hook):
        hook = ''
    plan = plan.model_copy(update={'accents':[accent for accent in plan.accents if not wrong_language(accent.text)]})
    try:
        if not stats.get('degraded'):
            plan, stats['critic'] = await critique(plan, words, duration, maximum, set(library()), story_skill, montage_mode=montage_mode)
    except Exception as error:
        logger.warning('AI Montage critic unavailable: %s', type(error).__name__)
        stats['critic'] = {'unavailable': type(error).__name__}
    plan = plan.model_copy(update={'accents':[accent for accent in plan.accents if not wrong_language(accent.text)]})
    if story_skill:
        # The Story Director has already selected the narrative. Effects may
        # repeat speech, but cannot silently remove its setup or payoff.
        audio_ranges = [(s.start + (plan.shots[i-1].audio_bridge if i else 0),
                         s.end + s.audio_bridge) for i, s in enumerate(plan.shots)]
        cursor = 0.0
        missing_pause = False
        for start, end in sorted(audio_ranges):
            missing_pause |= start > cursor + .08
            cursor = max(cursor, end)
        missing_pause |= cursor < duration - .08
        if (montage_mode == 'funny' and missing_pause) or any(
                not any(a <= w['start'] + .04 and b >= w['end'] - .04 for a,b in audio_ranges)
                for w in words):
            plan = MontagePlan.model_validate({'rationale':'Preserve the complete selected story',
                'skill':story_skill,'shots':[{'start':0,'end':duration,'reason':'Keep every story beat'}]})
            stats['story_preserved'] = True
    # FFmpeg cuts are allowed only in gaps between timed words, or at the clip edges.
    for index, shot in enumerate(plan.shots):
        boundaries = []
        if not index or not plan.shots[index-1].audio_bridge:
            boundaries.append(shot.start)
        if not shot.audio_bridge:
            boundaries.append(shot.end)
        for boundary in boundaries:
            if any(word['start'] + .04 < boundary < word['end'] - .04 for word in words):
                raise ValueError('AI Montage cut through a spoken word')
        if shot.audio_bridge and any(
            word['start'] + .04 < shot.end + shot.audio_bridge < word['end'] - .04
            for word in words
        ):
            raise ValueError('Audio bridge splits a spoken word')
    document=EditDocument.model_validate({
        'segments':[{'id':'montage','start':0,'end':plan.duration}],
        'words':project_words(plan,words),'captions':style,'hookTitle':hook or '',
        'framing':{'aspect':'original','fit':'contain'},
    }).validate_duration(plan.duration)
    with tempfile.TemporaryDirectory(prefix='montage-',dir=path.parent) as temporary:
        directory=Path(temporary)
        await run_in_thread(render_clean,path,directory/'clean.mp4',plan)
        await run_in_thread(render_document,directory,'montage',document,'reels')
        stats['technical_qa'] = await run_in_thread(technical_review,directory/'export-montage.mp4',plan.duration)
        try:
            review = ({'skipped': 'director_unavailable'} if stats.get('degraded') else
                      await render_review(directory/'export-montage.mp4',plan.duration,project_words(plan,words)))
        except Exception as error:
            logger.warning('AI Montage visual QA unavailable: %s', type(error).__name__)
            review = {'unavailable': type(error).__name__}
        stats['render_qa'] = review
        if review.get('graphics_bad') and (plan.accents or hook):
            # Render failures must propagate; never publish a damaged retry.
            plan = plan.model_copy(update={'accents': []})
            document = document.model_copy(update={'hookTitle': ''})
            await run_in_thread(render_clean,path,directory/'clean.mp4',plan)
            await run_in_thread(render_document,directory,'montage',document,'reels')
            stats['technical_qa'] = await run_in_thread(technical_review,directory/'export-montage.mp4',plan.duration)
            stats['render_qa']['rerendered_without_graphics'] = True
        await run_in_thread(technical_review,directory/'clean.mp4',plan.duration)
        # Both files are published by the existing MediaStorage sidecar lifecycle.
        shutil.copyfile(directory/'clean.mp4',path.with_suffix('.montage.mp4'))
        (directory/'export-montage.mp4').replace(path)
    metadata=clip_source_map_path(path)
    payload=json.loads(metadata.read_text()) if metadata.exists() else {}
    payload['montage']={'plan':plan.model_dump(),'document':document.model_dump(),'stats':stats}
    atomic_json(metadata,payload)
    return ' '.join(w.text for w in document.words)
