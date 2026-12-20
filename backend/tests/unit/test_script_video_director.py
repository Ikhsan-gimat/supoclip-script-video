import base64
import json
import subprocess
from unittest.mock import patch

import anthropic
import cv2
import httpx
import numpy as np
import pytest
from pydantic import ValidationError

from src.script_video.director import Direction, apply_direction, propose
from src.script_video.schema import Plan, synchronize
from src.script_video.render import render_shots


def materials():
    plan = Plan.model_validate({'scenes': [{'id':'demo','source_start':0,'source_end':3,'narration':'Look'}]})
    preview = synchronize(plan, 3, {'demo':3})
    return {'plan':plan.model_dump(), 'preview':preview.model_dump(), 'source_duration':3,
            'alignment':{'boundaries':[0,3], 'words':[{'text':'Look','scene_id':'demo','start':.5,'end':1}]}}


def edit():
    return {'scenes':[{'id':'demo','intervals':[{'start':1,'end':2.8,'mode':'crop','x':.8}],
                       'keywords':['Look'],'sound_effects':[], 'music_accents':[]}]}


def test_rejects_retiming_or_out_of_range_direction():
    for field, value in [('id','other'), ('source_start',1), ('intervals',[{'start':1,'end':4,'mode':'crop'}])]:
        patch_data = edit()
        patch_data['scenes'][0][field] = value
        with pytest.raises((ValueError, ValidationError)):
            apply_direction(materials(), Direction.model_validate(patch_data))


@pytest.mark.asyncio
async def test_storyboard_request_and_rendered_interval(tmp_path, monkeypatch):
    source = tmp_path/'source.mp4'
    subprocess.run(['ffmpeg','-loglevel','error','-f','lavfi','-i',
        'color=blue:s=320x180:r=30:d=3,drawbox=x=66:y=0:w=30:h=180:c=red:t=fill',
        '-threads','1',str(source)],check=True)
    def respond(request):
        body = json.loads(request.content)
        assert str(request.url) == 'https://strivershop.ru/claude/v1/messages'
        assert request.headers['x-api-key'] == 'fixture'
        assert body['tools'][0]['name'] == 'propose_edit'
        assert body['model'] == 'claude-sonnet-5-5'
        items = body['messages'][0]['content']
        assert json.loads(items[0]['text'])['words'] == [['Look',.5,1]]
        assert json.loads(items[-1]['text'])['general_style'] == 'Slow pacing'
        assert json.loads(items[-1]['text'])['editor_brief'] == 'Hold on red'
        image = cv2.imdecode(np.frombuffer(base64.b64decode(items[1]['source']['data']),np.uint8),1)
        assert image.shape[:2] == (404,960)
        return httpx.Response(200,json={'id':'msg_demo','model':body['model'],'type':'message',
            'role':'assistant','stop_reason':'tool_use','stop_sequence':None,
            'content':[{'type':'tool_use','id':'tool_demo','name':'propose_edit','input':edit()}], 'usage':{'input_tokens':1,'output_tokens':1}})
    sdk = anthropic.AsyncAnthropic
    def client(**kwargs):
        return sdk(**kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    with patch('src.script_video.director.anthropic.AsyncAnthropic', side_effect=client):
        plan, preview = await propose(source, materials(), 'Hold on red', 'fixture', general_style='Slow pacing')
    assert preview.model_dump() == materials()['preview']
    from src.script_video.tracking import Detector, Subject
    assert plan.scenes[0].framing.verify_subject
    # Claude aimed at empty blue background. The detected subject is on the left.
    monkeypatch.setattr(Detector, 'detect', lambda *args: [Subject(0,.9,.20,.30,.1,.9)])
    render_shots(source,tmp_path,plan,preview,'adaptive')
    def pixel(at):
        return subprocess.check_output(['ffmpeg','-v','error','-ss',str(at),'-i',str(tmp_path/'scene-0000.mkv'),
            '-vf','crop=8:8:(iw-8)/2:(ih-8)/2,scale=1:1','-frames:v','1','-pix_fmt','rgb24','-f','rawvideo','-'])
    assert pixel(.5)[2] > 170
    assert pixel(1.5)[0] > 170
    assert pixel(2.9)[2] > 170


def test_unverified_subject_or_group_cannot_force_a_directed_crop():
    from src.script_video.schema import FramingInterval
    from src.script_video.visual import verified_window
    interval = FramingInterval(start=0,end=3,mode='crop',x=.8)
    for samples in ([], [None]*6, [{'x':.5,'width':.8}]*6):
        assert verified_window(interval, {'subject_samples':samples,'sample_period':.5}, .316) is None
