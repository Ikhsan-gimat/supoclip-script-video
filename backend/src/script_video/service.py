"""Worker branch, entered before any standard transcription/AI planning."""
import asyncio
import math
import shutil
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from ..editor_document import CaptionStyle
from ..media.ffmpeg import ffprobe_duration
from ..media_storage import MediaStorage
from ..repositories.edit_transaction import TaskCancelled
from ..repositories.generation_allowance_guard import generation_allowance_guard
from ..services.billing_service import BillingService
from ..utils.async_helpers import run_in_thread
from .schema import Plan, synchronize
from .render import render
from .visual import measure, geometry, needs_tracker, repeated_scene_warning
from .quality import verify_export


async def process(service, task: dict, manifest: dict, progress_callback=None,
                  should_cancel=None, clip_ready_callback=None):
    task_id, db = str(task['id']), service.db
    plan = Plan.model_validate(manifest['plan'])
    captions = CaptionStyle.model_validate(manifest['captions'])
    storage = MediaStorage()
    cancel = threading.Event()
    source = None
    monitor_task = None
    scene_progress = {'done': 0, 'reported': 0, 'total': len(plan.scenes)}

    async def check():
        if should_cancel and await should_cancel():
            cancel.set()
            raise TaskCancelled()

    async def progress(value, message, status='processing'):
        await check()
        changed = await service.task_repo.update_task_status(db, task_id, status,
            progress=value, progress_message=message, expected_statuses=['queued', 'processing'])
        if changed is False:
            raise TaskCancelled()
        if progress_callback:
            await progress_callback(value, message, status)

    async def monitor():
        while True:
            if should_cancel and await should_cancel():
                cancel.set()
                return
            if scene_progress['done'] > scene_progress['reported']:
                done, total = scene_progress['done'], scene_progress['total']
                await progress(30+int(50*done/total), f'Rendering scene {done}/{total}')
                scene_progress['reported'] = done
            await asyncio.sleep(.5)

    def shot_ready(done, total):
        scene_progress.update(done=done, total=total)

    if service.config.monetization_enabled:
        async with generation_allowance_guard(db, task['user_id'], enabled=True):
            await BillingService(db, service.config).assert_can_resume_task(task['user_id'], task_id, require_active_plan=False)
    await progress(5, 'Loading Script-to-Video materials')
    await service.task_repo.update_task_runtime_metadata(db, task_id, started_at=datetime.utcnow(), cache_hit=False)
    await db.commit()
    try:
        if task['source_type'] == 'youtube':
            source = await service.video_service.download_video(task['source_url'], task_id=task_id)
        else:
            source = await service.video_service.resolve_stored_upload(task['source_url'])
        if not source or not source.is_file():
            raise ValueError('Source video is unavailable')
        voice = await run_in_thread(storage.local_path, manifest['voice'])
        music = await run_in_thread(storage.local_path, manifest['music']) if manifest.get('music') else None
        source_duration = await run_in_thread(ffprobe_duration, source)
        voice_duration = await run_in_thread(ffprobe_duration, voice)
        if abs(voice_duration-manifest['audio_duration']) > .05:
            raise ValueError('Narration duration changed. Check materials again.')
        alignment = manifest['alignment']
        boundaries = alignment['boundaries']
        preview = synchronize(plan, source_duration, {s.id: boundaries[i+1]-boundaries[i] for i,s in enumerate(plan.scenes)})
        monitor_task = asyncio.create_task(monitor())
        await progress(20, 'Checking scene motion, brightness and framing')
        analyses = []
        signatures = []
        for scene, timing in zip(plan.scenes, preview.scenes):
            await check()
            analysis = await run_in_thread(measure, source, timing, track=needs_tracker(scene, manifest.get('fit', 'contain')), should_cancel=cancel.is_set)
            _, framing_warnings = await run_in_thread(geometry, source, scene, timing, manifest.get('fit', 'contain'), analysis)
            preview.warnings.extend(analysis['warnings']+framing_warnings)
            signature = analysis.pop('signature', [])
            repeated = repeated_scene_warning(timing, signature, signatures)
            if repeated:
                preview.warnings.append(repeated)
            signatures.append((timing, signature))
            analyses.append(analysis)
        await service.task_repo.save_workflow_plan(db, task_id, {'mode': 'script-to-video',
            'scenes': [t.model_dump() for t in preview.scenes],
            'warnings': alignment['warnings']+preview.warnings, 'duration': preview.duration})
        await progress(30, 'Assembling gameplay and continuous narration')
        root = Path(service.config.temp_dir)/'clips'
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=f'script-{task_id}-', dir=root) as temporary:
            directory = Path(temporary)
            output = await run_in_thread(render, source, voice, music, directory, plan, preview,
                                         alignment, captions.model_dump(), should_cancel=cancel.is_set, fit=manifest.get('fit', 'contain'), on_progress=shot_ready, analyses=analyses)
            await run_in_thread(verify_export, output, preview.duration)
            monitor_task.cancel()
            await asyncio.gather(monitor_task, return_exceptions=True)
            monitor_task = None
            await progress(90, 'Saving Script-to-Video')
            # Local clips must outlive this render's scratch directory too.
            destination = root/f'{task_id}-script.mp4'
            shutil.copyfile(output, destination)
            for suffix in ('.source_map.json', '.montage.mp4'):
                shutil.copyfile(output.with_suffix(suffix), destination.with_suffix(suffix))
            async with service._processing_transaction(task_id):
                await check()
                clip_id = await service.clip_repo.create_clip(db, task_id=task_id,
                    filename=destination.name, file_path=str(destination), start_time='00:00',
                    end_time=f'{int(preview.duration)//60:02d}:{int(preview.duration)%60:02d}',
                    duration=math.ceil(preview.duration*30)/30, text=' '.join(s.narration for s in plan.scenes),
                    relevance_score=0, reasoning='Script-to-Video', clip_order=1,
                    workflow_meta={'mode': 'script-to-video'})
                await service.task_repo.update_task_clips(db, task_id, [clip_id])
            if clip_ready_callback:
                clip = await service.clip_repo.get_clip_by_id(db, clip_id)
                await clip_ready_callback(0, 1, clip)
            await progress(100, 'Complete!', 'completed')
            await service.task_repo.update_task_runtime_metadata(db, task_id, completed_at=datetime.utcnow(), error_code='')
            if storage.enabled:
                for path in (destination, destination.with_suffix('.source_map.json'), destination.with_suffix('.montage.mp4')):
                    path.unlink(missing_ok=True)
            return {'task_id': task_id, 'clips_count': 1}
    except InterruptedError:
        raise TaskCancelled() from None
    finally:
        if monitor_task is not None:
            monitor_task.cancel()
            await asyncio.gather(monitor_task, return_exceptions=True)
        await run_in_thread(service._cleanup_source_video, source, task['source_type'], task['source_url'])
