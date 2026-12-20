"""Script-to-Video acceptance and preview; shares task storage, billing and queue."""
import json
import hashlib
import os
import anthropic
import math
import secrets
import tempfile
from subprocess import SubprocessError
from pathlib import Path
from contextlib import asynccontextmanager
from redis.exceptions import LockNotOwnedError

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from ...config import get_config
from ...database import get_db
from ...editor_document import CaptionStyle
from ...media.ffmpeg import ffprobe_duration, ffprobe_has_audio
from ...media.upload_ingest import foreign_upload
from ...media_storage import MediaStorage, media_work
from ...repositories.generation_allowance_guard import generation_allowance_guard, GenerationAllowanceBusy
from ...repositories.media_repository import queue_delete
from ...repositories.task_idempotency_repository import TaskIdempotencyReplay
from ...script_video.director import propose
from ...script_video.alignment import align, whisper_words
from ...script_video.schema import synchronize, validate_source
from ...script_video.import_plan import import_plan, validation_message
from ...services.billing_service import BillingLimitExceeded, BillingService
from ...services.task_service import TaskService
from ...utils.async_helpers import run_in_thread
from ...workers.job_queue import JobQueue
from . import tasks
from .media import _read_limited_upload_form, _write_upload_to_disk

router = APIRouter(prefix='/tasks/script-to-video', tags=['script-to-video'])
MAX_AUDIO_BYTES = 100 * 1024 * 1024


def probe_audio(path: Path, limit: float) -> float:
    try:
        duration = ffprobe_duration(path)
        has_audio = ffprobe_has_audio(path)
    except (RuntimeError, OSError, SubprocessError):
        raise ValueError('Unable to read this audio file. Upload a playable MP3 or WAV.') from None
    if not math.isfinite(duration) or not 0 < duration <= limit or not has_audio:
        raise ValueError(f'Audio must contain a playable track and last at most {int(limit)} seconds')
    return duration


@router.post('/preflight')
@media_work
async def preflight(request: Request, db: AsyncSession = Depends(get_db)):
    user_id = await tasks._get_user_id_from_headers(request, db)
    config, storage = get_config(), MediaStorage()
    # Each request uploads one audio. Optional music is uploaded separately using the same route.
    form = await _read_limited_upload_form(request, MAX_AUDIO_BYTES)
    references = []
    created_references = []
    try:
        plan, import_warnings = import_plan(str(form.get('plan', '')))
        source = str(form.get('source', '')).strip()
        if not (source.startswith('upload://') or tasks.VideoService.determine_source_type(source) == 'youtube'):
            raise ValueError('Choose a YouTube URL or an uploaded video')
        billing = await BillingService(db).get_usage_summary(user_id)
        if source.startswith('upload://'):
            if await foreign_upload(db, source, user_id):
                raise HTTPException(status_code=404, detail='Video file not found')
            source_duration = await tasks._preflight_upload_source(source, user_id, billing['max_upload_duration_seconds'], db)
        else:
            metadata = await tasks._preflight_youtube_source(source, billing['max_youtube_duration_seconds'])
            source_duration = float(metadata['duration'])
        # Cheap source bounds validation happens before local speech recognition.
        validate_source(plan, source_duration)
        await BillingService(db).assert_can_create_task(user_id, source_duration)
        voice = form.get('voice')
        if not isinstance(voice, UploadFile) or Path(voice.filename or '').suffix.lower() not in {'.mp3', '.wav'}:
            raise ValueError('Upload one complete MP3 or WAV narration file')
        token = secrets.token_hex(24)
        root = Path(config.temp_dir) / 'script-inputs' / token
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='script-upload-', dir=config.temp_dir) as temporary:
            local = Path(temporary)/('voice'+Path(voice.filename).suffix.lower())
            await _write_upload_to_disk(voice, local, MAX_AUDIO_BYTES)
            audio_duration = await run_in_thread(probe_audio, local, 600)
            await db.commit()  # Do not hold a database transaction while Whisper runs.
            recognized = await run_in_thread(whisper_words, local, plan, config.whisper_model)
            alignment = align(plan, recognized, audio_duration)
            alignment['warnings'] = import_warnings + alignment['warnings']
            boundaries = alignment['boundaries']
            preview = synchronize(plan, source_duration, {s.id: boundaries[i+1]-boundaries[i] for i, s in enumerate(plan.scenes)})
            # The existing storage persists inputs to the bucket for remote workers.
            target = root/local.name
            local.replace(target)
            try:
                reference = await run_in_thread(storage.persist_clip, str(target), f'script-inputs-{token}')
            finally:
                if storage.enabled:
                    target.unlink(missing_ok=True)
            references.append(reference)
            created_references.append(reference)
        music_reference = str(form.get('music', '')) or None
        # A music token names only a previously authenticated upload, never a client path.
        if music_reference:
            payload = await (await JobQueue.get_pool()).get(f'script-music:{user_id}:{music_reference}')
            if not payload:
                raise ValueError('Music upload expired; upload it again')
            music_reference = payload.decode() if isinstance(payload, bytes) else payload
            references.append(music_reference)
        elif any(scene.music_accents for scene in plan.scenes):
            alignment['warnings'].append('Music accents have no audible effect without an uploaded background music track.')
        manifest = {'sync_version': 2, 'plan': plan.model_dump(), 'source': source, 'source_duration': source_duration,
                    'voice': reference, 'music': music_reference, 'alignment': alignment,
                    'preview': preview.model_dump(), 'audio_duration': audio_duration}
        # Drafts expire; the deletion outbox removes abandoned media on its owning machine/bucket.
        for ref in references:
            await queue_delete(db, ref)
            await db.execute(text("UPDATE media_deletions SET next_attempt_at = NOW() + INTERVAL '24 hours' WHERE file_path = :path"), {'path': ref})
        await db.commit()
        await (await JobQueue.get_pool()).setex(f'script-preview:{user_id}:{token}', 23*3600, json.dumps(manifest))
        return {'token': token, **preview.model_dump(), 'alignment_confidence': alignment['confidence'],
                'warnings': alignment['warnings']+preview.warnings, 'audio_duration': audio_duration}
    except (ValueError, ValidationError) as exc:
        for ref in created_references:
            await run_in_thread(storage.delete, ref)
        raise HTTPException(status_code=422, detail=validation_message(exc)) from None
    except BillingLimitExceeded as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from None
    finally:
        await form.close()


@router.post('/music')
async def upload_music(request: Request, db: AsyncSession = Depends(get_db)):
    user_id = await tasks._get_user_id_from_headers(request, db)
    form = await _read_limited_upload_form(request, MAX_AUDIO_BYTES)
    try:
        upload = form.get('music')
        if not isinstance(upload, UploadFile) or Path(upload.filename or '').suffix.lower() not in {'.mp3', '.wav'}:
            raise HTTPException(status_code=422, detail='Upload MP3 or WAV music')
        token = secrets.token_hex(24)
        root = Path(get_config().temp_dir)/'script-inputs'/token
        root.mkdir(parents=True, exist_ok=True)
        target = root/('music'+Path(upload.filename).suffix.lower())
        await _write_upload_to_disk(upload, target, MAX_AUDIO_BYTES)
        try:
            duration = await run_in_thread(probe_audio, target, 3600)
        except ValueError as exc:
            target.unlink(missing_ok=True)
            raise HTTPException(status_code=422, detail=validation_message(exc)) from None
        storage = MediaStorage()
        try:
            reference = await run_in_thread(storage.persist_clip, str(target), f'script-inputs-{token}')
        finally:
            if storage.enabled:
                target.unlink(missing_ok=True)
        await queue_delete(db, reference)
        await db.execute(text("UPDATE media_deletions SET next_attempt_at = NOW() + INTERVAL '24 hours' WHERE file_path = :path"), {'path': reference})
        await db.commit()
        await (await JobQueue.get_pool()).setex(f'script-music:{user_id}:{token}', 23*3600, reference)
        return {'token': token, 'duration': duration}
    finally:
        await form.close()


@asynccontextmanager
async def _direction_lock(pool, receipt):
    lock = pool.lock(receipt+':planning', timeout=900)
    if not await lock.acquire(blocking=False):
        raise HTTPException(409, 'A proposal for these materials is already in progress.')
    try:
        yield
    finally:
        try:
            await lock.release()
        except LockNotOwnedError:
            pass


@router.post('/direction')
@media_work
async def direction(request: Request, db: AsyncSession = Depends(get_db)):
    user_id = await tasks._get_user_id_from_headers(request, db)
    data = await tasks._read_json_object(request)
    if os.getenv('SCRIPT_VIDEO_ALLOW_STRIVER', '').strip().lower() != 'true':
        raise HTTPException(403, 'External proposals are disabled on this server.')
    if data.get('share_with_striver') is not True:
        raise HTTPException(403, 'Confirm sharing this material with Striver first.')
    token, brief = data.get('token'), data.get('brief', '')
    style = data.get('general_style', '')
    if (not isinstance(token, str) or len(token) != 48 or
            any(not isinstance(value, str) or len(value) > 2000 for value in (style, brief))):
        raise HTTPException(422, 'Check materials and use up to 2000 characters per instruction.')
    pool = await JobQueue.get_pool()
    receipt = f'script-preview:{user_id}:{token}'
    payload = await pool.get(receipt)
    if not payload:
        raise HTTPException(422, 'Preview expired. Check materials again.')
    manifest = json.loads(payload)
    proposal_id = hashlib.sha256(json.dumps([style, brief], ensure_ascii=False).encode()).hexdigest()
    cache = receipt+':direction:'+proposal_id
    cached = await pool.get(cache)
    if cached:
        return json.loads(cached)
    key = os.environ.get('STRIVER_API_KEY', '').strip()
    if not key:
        raise HTTPException(503, 'Set STRIVER_API_KEY in the backend environment to use Claude via Striver.')
    try:
        await BillingService(db).assert_can_create_task(user_id, manifest['source_duration'])
    except BillingLimitExceeded as exc:
        raise HTTPException(402, str(exc)) from None
    await db.commit()
    # Coalesce double clicks and overlapping paid requests for the same preview.
    async with _direction_lock(pool, receipt):
        cached = await pool.get(cache)
        if cached:
            return json.loads(cached)
        videos = tasks.VideoService()
        source = manifest['source']
        try:
            path = (await videos.resolve_stored_upload(source) if source.startswith('upload://')
                    else await videos.download_video(source))
            if not path or not path.is_file():
                raise HTTPException(422, 'Source video unavailable for storyboard generation.')
            plan, _ = await propose(path, manifest, brief, key, general_style=style)
        except anthropic.AuthenticationError:
            raise HTTPException(503, 'Striver rejected STRIVER_API_KEY.') from None
        except anthropic.RateLimitError:
            raise HTTPException(429, 'Claude is busy or its API quota has been reached.') from None
        except anthropic.APIStatusError as exc:
            if exc.status_code == 402:
                raise HTTPException(402, 'Insufficient Striver API balance.') from None
            if exc.status_code == 403:
                raise HTTPException(403, 'Striver denied access for this key.') from None
            if exc.status_code == 529:
                raise HTTPException(503, 'Striver reports that Claude is overloaded. Try again later.') from None
            raise HTTPException(502, f'Striver could not complete the proposal (HTTP {exc.status_code}).') from None
        except anthropic.APIError:
            raise HTTPException(502, 'Claude could not complete the proposal. Your JSON is still available.') from None
        except ValueError as exc:
            raise HTTPException(422, validation_message(exc)) from None
        result = {'direction': proposal_id, 'plan': plan.model_dump(exclude_none=True, exclude_defaults=True)}
        await pool.setex(cache, max(1, await pool.ttl(receipt)), json.dumps(result))
        return result


@router.post('/create')
async def create(request: Request, db: AsyncSession = Depends(get_db)):
    user_id = await tasks._get_user_id_from_headers(request, db)
    data = await tasks._read_json_object(request)
    token = data.get('token')
    if not isinstance(token, str) or len(token) != 48:
        raise HTTPException(status_code=422, detail='Check your materials before rendering')
    payload = await (await JobQueue.get_pool()).get(f'script-preview:{user_id}:{token}')
    if not payload:
        raise HTTPException(status_code=422, detail='Preview expired. Check materials again.')
    manifest = json.loads(payload)
    if manifest.get('sync_version') != 2:
        raise HTTPException(status_code=422, detail='Scene synchronization has changed. Check materials and review the new timing before rendering.')
    proposal_id = data.get('direction')
    if proposal_id is not None:
        if not isinstance(proposal_id, str) or len(proposal_id) != 64:
            raise HTTPException(422, 'Invalid proposal receipt.')
        draft = await (await JobQueue.get_pool()).get(f'script-preview:{user_id}:{token}:direction:{proposal_id}')
        if not draft:
            raise HTTPException(422, 'Proposal expired. Check your saved JSON to render locally.')
        manifest['plan'] = json.loads(draft)['plan']
    try:
        captions = CaptionStyle.model_validate(data.get('captions', {}))
        # Script-only safe zone leaves space for platform controls and the caption box.
        captions.y = min(.72, max(.2, captions.y))
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=validation_message(exc)) from None
    # Same preview can be submitted repeatedly without creating or charging duplicate tasks.
    key = ('script:'+token, hashlib.sha256(json.dumps({'captions': captions.model_dump(), 'fit': data.get('fit', 'contain')}, sort_keys=True).encode()).hexdigest())
    if proposal_id:
        key = (key[0], hashlib.sha256((key[1]+proposal_id).encode()).hexdigest())
    replay = await tasks._replay_task(db, user_id, key)
    if replay:
        return replay
    service = TaskService(db)
    try:
        async with generation_allowance_guard(db, user_id, enabled=get_config().monetization_enabled):
            await BillingService(db).assert_can_create_task(user_id, manifest['source_duration'])
            task_id = await service.create_task_with_source(
                user_id, manifest['source'], title='Script-to-Video',
                source_duration_seconds=math.ceil(manifest['source_duration']),
                workflow_options={'script_to_video': {**manifest, 'captions': captions.model_dump(), 'fit': data.get('fit') if data.get('fit') in ('cover', 'contain', 'adaptive') else 'contain'}},
                idempotency=key,
            )
            # Accepted inputs belong to the task and survive until task deletion.
            for ref in (manifest['voice'], manifest.get('music')):
                if ref:
                    await db.execute(text('DELETE FROM media_deletions WHERE file_path = :path'), {'path': ref})
            await db.commit()
            job_id = task_id+':'+secrets.token_hex(16)
            source_type = service.video_service.determine_source_type(manifest['source'])
            await tasks._save_task_source_metadata(task_id, {
                'processing_job_id': job_id, 'url': manifest['source'], 'source_type': source_type,
                'output_format': 'vertical', 'add_subtitles': captions.enabled,
            }, db=db)
            try:
                adapter = getattr(request.app.state, 'queue_adapter', JobQueue)
                await adapter.enqueue_processing_job('process_video_task', 'fast', task_id,
                    manifest['source'], source_type, user_id, _job_id=job_id)
            except Exception:
                await service.task_repo.update_task_status(db, task_id, 'error', progress=0,
                    progress_message='Could not queue generation. Retry this task.')
                raise
            return {'task_id': task_id, 'job_id': job_id}
    except TaskIdempotencyReplay:
        return await tasks._replay_task(db, user_id, key)
    except BillingLimitExceeded as exc:
        raise HTTPException(status_code=402, detail=str(exc)) from None
    except GenerationAllowanceBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
