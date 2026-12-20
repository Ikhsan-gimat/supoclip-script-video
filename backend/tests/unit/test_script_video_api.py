import inspect
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from src.api.routes import script_video
from src.services.task_service import TaskService


class MemoryPool:
    def __init__(self):
        self.values = {}

    async def setex(self, key, _expiry, value):
        self.values[key] = value

    async def get(self, key):
        return self.values.get(key)


@pytest.fixture
async def client(monkeypatch, tmp_path):
    pool = MemoryPool()
    db = SimpleNamespace(commit=AsyncMock(), execute=AsyncMock())
    app = FastAPI()
    app.include_router(script_video.router)
    app.dependency_overrides[script_video.get_db] = lambda: db
    monkeypatch.setattr(script_video.tasks, '_get_user_id_from_headers', AsyncMock(return_value='demo-owner'))
    monkeypatch.setattr(script_video, 'get_config', lambda: SimpleNamespace(temp_dir=str(tmp_path), whisper_model='base'))
    monkeypatch.setattr(script_video.JobQueue, 'get_pool', AsyncMock(return_value=pool))
    monkeypatch.setattr(script_video, 'foreign_upload', AsyncMock(return_value=False))
    monkeypatch.setattr(script_video.tasks, '_preflight_upload_source', AsyncMock(return_value=6))
    billing = SimpleNamespace(get_usage_summary=AsyncMock(return_value={'max_upload_duration_seconds': 3600}),
                              assert_can_create_task=AsyncMock())
    monkeypatch.setattr(script_video, 'BillingService', lambda db: billing)
    monkeypatch.setattr(script_video, 'queue_delete', AsyncMock())
    monkeypatch.setattr(script_video, 'MediaStorage', lambda: SimpleNamespace(enabled=False, persist_clip=lambda path, task: path, delete=lambda path: None))
    monkeypatch.setattr(script_video, 'ffprobe_duration', lambda path: 2.)
    monkeypatch.setattr(script_video, 'ffprobe_has_audio', lambda path: True)
    monkeypatch.setattr(script_video, 'whisper_words', lambda path, plan, model: [
        {'text': 'First', 'start': .1, 'end': .6}, {'text': 'second', 'start': 1.1, 'end': 1.6}])
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as value:
        yield value, pool


def data():
    return {'source': 'upload://demo.mp4', 'plan': json.dumps({'scenes': [
        {'id': 'a', 'source_start': 4, 'source_end': 5, 'narration': 'First'},
        {'id': 'b', 'source_start': 0, 'source_end': 1, 'narration': 'second'},
    ]})}


async def test_preflight_requires_audio(client):
    http, _ = client
    result = await http.post('/tasks/script-to-video/preflight', data=data(), files={'other': ('demo.txt', b'demo')})
    assert result.status_code == 422
    assert 'complete MP3 or WAV' in result.json()['detail']


async def test_preflight_returns_real_timing_and_owner_scoped_receipt(client):
    http, pool = client
    result = await http.post('/tasks/script-to-video/preflight', data=data(), files={'voice': ('voice.wav', b'demo', 'audio/wav')})
    assert result.status_code == 200, result.text
    body = result.json()
    assert body['duration'] == body['audio_duration'] == 2
    assert [s['id'] for s in body['scenes']] == ['a', 'b']
    receipt = json.loads(pool.values['script-preview:demo-owner:'+body['token']])
    assert receipt['alignment']['boundaries'] == pytest.approx([0, .85, 2])
    assert receipt['voice']
    # Another owner cannot supply a reference or a fabricated receipt.
    rejected = await http.post('/tasks/script-to-video/create', json={'token': 'f'*48})
    assert rejected.status_code == 422


async def test_bounds_rejected_before_whisper(client, monkeypatch):
    http, _ = client
    recognition = MagicMock(side_effect=AssertionError('must not transcribe invalid plans'))
    monkeypatch.setattr(script_video, 'whisper_words', recognition)
    payload = data()
    plan = json.loads(payload['plan']); plan['scenes'][0]['source_end'] = 20
    payload['plan'] = json.dumps(plan)
    response = await http.post('/tasks/script-to-video/preflight', data=payload, files={'voice': ('voice.wav', b'demo')})
    assert response.status_code == 422
    recognition.assert_not_called()


async def test_worker_dispatch_cannot_enter_standard_ai_pipeline(monkeypatch, tmp_path):
    service = TaskService(MagicMock())
    service.config = SimpleNamespace(temp_dir=str(tmp_path))
    task = {'id': 'demo', 'workflow_options': {'script_to_video': {'plan': 'demo'}}}
    service.task_repo.get_task_by_id = AsyncMock(return_value=task)
    service.video_service.process_video_complete = AsyncMock(side_effect=AssertionError('standard analysis forbidden'))
    process = AsyncMock(return_value={'task_id': 'demo', 'clips_count': 1})
    monkeypatch.setattr('src.script_video.service.process', process)
    original = inspect.unwrap(TaskService.process_task)
    result = await original(service, 'demo', 'upload://demo.mp4', 'video_url', 'demo-owner')
    assert result['clips_count'] == 1
    process.assert_awaited_once()
    service.video_service.process_video_complete.assert_not_awaited()


async def test_corrupt_audio_is_validation_error_before_whisper(client, monkeypatch):
    http, _ = client
    monkeypatch.setattr(script_video, 'ffprobe_duration', MagicMock(side_effect=RuntimeError('invalid container')))
    recognition = MagicMock(side_effect=AssertionError('must not transcribe corrupt audio'))
    monkeypatch.setattr(script_video, 'whisper_words', recognition)
    response = await http.post('/tasks/script-to-video/preflight', data=data(), files={'voice': ('voice.wav', b'invalid')})
    assert response.status_code == 422
    assert 'playable MP3 or WAV' in response.json()['detail']
    recognition.assert_not_called()


async def test_preflight_accepts_external_scene_fields_and_keeps_import_warnings(client):
    http, pool = client
    payload = data()
    plan = json.loads(payload['plan'])
    plan.update(title='Demo', source_video='https://www.youtube.com/watch?v=EFLcrYJEkpc', target_duration_sec=5)
    for index, scene in enumerate(plan['scenes']):
        scene.update(id=index+1, voice_pause_after=.2, role='context',
                     game_audio={'enabled': False, 'volume_db': -40, 'focus': None},
                     effects={'transition_out': 'cut'}, music={'mood': 'tense'})
    payload['plan'] = json.dumps(plan)
    response = await http.post('/tasks/script-to-video/preflight', data=payload, files={'voice': ('voice.wav', b'demo')})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['duration'] == pytest.approx(2.4)
    assert any('Effects recommendations' in warning for warning in body['warnings'])
    saved = json.loads(pool.values['script-preview:demo-owner:'+body['token']])
    assert saved['plan']['scenes'][0]['game_volume'] == 0
    assert saved['plan']['scenes'][0]['pause_after'] == .2
    assert saved['alignment']['warnings'] == body['warnings'][:len(saved['alignment']['warnings'])]


async def test_preflight_supports_linear_volume_and_original_dialogue_scene(client):
    http, pool = client
    payload = data()
    plan = json.loads(payload['plan'])
    plan.update(project='Demo', source_url='https://www.youtube.com/watch?v=EUvMbxuNTqA')
    plan['scenes'].insert(1, {'id': 'dialogue', 'source_start': 2, 'source_end': 3,
        'narration': '', 'voice_file': None, 'game_audio': {'enabled': True, 'volume': 1, 'notes': 'Keep dialogue'}})
    payload['plan'] = json.dumps(plan)
    response = await http.post('/tasks/script-to-video/preflight', data=payload, files={'voice': ('voice.wav', b'demo')})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['duration'] == pytest.approx(3)
    assert [s['id'] for s in body['scenes']] == ['a', 'dialogue', 'b']
    assert body['scenes'][1]['audio_duration'] == 0
    assert body['scenes'][1]['video_duration'] == 1
    saved = json.loads(pool.values['script-preview:demo-owner:'+body['token']])
    assert saved['alignment']['boundaries'] == pytest.approx([0, .85, .85, 2])


async def test_direction_cached_and_scoped_to_materials(client, monkeypatch, tmp_path):
    http, pool = client
    first = await http.post('/tasks/script-to-video/preflight', data=data(), files={'voice':('voice.wav',b'demo')})
    token = first.json()['token']
    path = tmp_path/'source.mp4'
    path.touch()
    monkeypatch.setattr(script_video.tasks.VideoService, 'resolve_stored_upload', AsyncMock(return_value=path))
    from src.script_video.schema import Plan
    plan = Plan.model_validate(json.loads(data()['plan']))
    plan.scenes[0].keywords = ['First']
    propose = AsyncMock(return_value=(plan,None))
    monkeypatch.setattr(script_video,'propose',propose)
    monkeypatch.setenv('STRIVER_API_KEY', 'fixture')
    pool.ttl = AsyncMock(return_value=60)
    pool.lock = MagicMock(return_value=AsyncMock())
    request = {'token':token,'brief':'Keep the action visible'}
    route = '/tasks/script-to-video/direction'
    monkeypatch.delenv('SCRIPT_VIDEO_ALLOW_STRIVER', raising=False)
    assert (await http.post(route, json={**request, 'share_with_striver': True})).status_code == 403
    monkeypatch.setenv('SCRIPT_VIDEO_ALLOW_STRIVER', 'true')
    assert (await http.post(route, json=request)).status_code == 403
    assert (await http.post(route, json={**request, 'share_with_striver': 'false'})).status_code == 403
    propose.assert_not_awaited()
    request['share_with_striver'] = True
    a = await http.post('/tasks/script-to-video/direction',json=request)
    b = await http.post('/tasks/script-to-video/direction',json=request)
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert a.json()['plan']['scenes'][0]['keywords'] == ['First']
    assert len(a.json()['direction']) == 64
    propose.assert_awaited_once()
    changed = await http.post('/tasks/script-to-video/direction', json={**request, 'general_style':'Hold shots'})
    assert changed.status_code == 200 and changed.json()['direction'] != a.json()['direction']
    assert propose.await_args.kwargs['general_style'] == 'Hold shots'
    rejected = await http.post('/tasks/script-to-video/create',json={'token':token,'direction':'f'*64})
    assert rejected.status_code == 422
