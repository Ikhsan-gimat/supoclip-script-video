"""Database-backed acceptance -> existing worker -> editable MP4, with demo media only."""
import json
import subprocess
import pytest
from pathlib import Path
from unittest.mock import AsyncMock

from sqlalchemy import text

from src.api.routes import script_video
from src.services.task_service import TaskService
from src.media.ffmpeg import ffprobe_duration
from tests.fixtures.factories import create_user
from tests.integration.test_task_workflows import headers_for


async def test_script_video_acceptance_worker_and_retry(client, app, db_session, monkeypatch, tmp_path):
    # Run against a dedicated test database. No provider, YouTube or email calls.
    user = await create_user(db_session)
    app.state.config.temp_dir = str(tmp_path)
    app.state.config.monetization_enabled = False
    app.state.config.media_storage = 'local'
    source = tmp_path/'uploads'/'script-demo.mp4'
    source.parent.mkdir()
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','testsrc2=size=320x180:rate=30:duration=6',
                    '-f','lavfi','-i','sine=frequency=150:duration=6','-c:v','libx264','-c:a','aac',str(source)], check=True)
    voice = tmp_path/'voice.wav'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','sine=frequency=440:duration=3',str(voice)], check=True)
    async def foreign(*args):
        return False
    monkeypatch.setattr(script_video, 'foreign_upload', foreign)
    # ASR is separately exercised with a real spoken track; deterministic timings here isolate queue/DB behavior.
    monkeypatch.setattr(script_video, 'whisper_words', lambda *args: [
        {'text': 'First', 'start': .1, 'end': .6}, {'text': 'second', 'start': 1.1, 'end': 1.6},
        {'text': 'repeat', 'start': 2.1, 'end': 2.6}])
    plan = {'scenes': [
        {'id': 'one', 'source_start': 4, 'source_end': 5, 'narration': 'First'},
        {'id': 'two', 'source_start': 0, 'source_end': 1, 'narration': 'second', 'pause_before': .2},
        {'id': 'three', 'source_start': 4, 'source_end': 5, 'narration': 'repeat'},
    ]}
    headers = headers_for(user['id'])
    result = await client.post('/tasks/script-to-video/preflight', headers=headers,
        data={'source': 'upload://script-demo.mp4', 'plan': json.dumps(plan)},
        files={'voice': ('voice.wav', voice.read_bytes(), 'audio/wav')})
    assert result.status_code == 200, result.text
    preview = result.json()
    assert preview['duration'] == pytest.approx(3.2)
    request = {'token': preview['token'], 'captions': {'enabled': True}}
    accepted = await client.post('/tasks/script-to-video/create', headers=headers, json=request)
    assert accepted.status_code == 200, accepted.text
    task_id = accepted.json()['task_id']
    replay = await client.post('/tasks/script-to-video/create', headers=headers, json=request)
    assert replay.json()['task_id'] == task_id
    stored = await TaskService(db_session).task_repo.get_task_by_id(db_session, task_id)
    assert stored['workflow_options']['script_to_video']['alignment']['boundaries'] == pytest.approx([0, .85, 1.85, 3])
    service = TaskService(db_session, config=app.state.config)
    service.video_service.process_video_complete = AsyncMock(side_effect=AssertionError('AI pipeline forbidden'))
    result = await service.process_task(task_id, 'upload://script-demo.mp4', 'video_url', user['id'])
    service.video_service.process_video_complete.assert_not_called()
    assert result['clips_count'] == 1
    task = await service.get_task_with_clips(task_id)
    assert task['status'] == 'completed'
    clips = await service.clip_repo.get_clips_by_task(db_session, task_id)
    assert len(clips) == 1
    assert ffprobe_duration(Path(clips[0]['file_path'])) >= 3.2
    assert Path(clips[0]['file_path']).with_suffix('.montage.mp4').exists()
    from src.workers.media_cleanup import referenced
    from src.media_storage import MediaStorage
    assert await referenced(db_session, stored['workflow_options']['script_to_video']['voice'], MediaStorage())
    # Avoid retaining synthetic users and assets when run repeatedly.
    await service.delete_task(task_id)
    await db_session.execute(text('DELETE FROM users WHERE id=:id'), {'id': user['id']})
    await db_session.commit()
