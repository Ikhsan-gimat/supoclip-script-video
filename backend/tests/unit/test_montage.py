import json
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError
from src.montage.schema import MontagePlan
from src.montage.render import library, project_words, render_clean
from src.workflows.contracts import WorkflowOptions
from src.workflows.options import parse_workflow_request


def plan(**changes):
    return MontagePlan.model_validate({
        'rationale':'Keep the reveal and replay the reaction',
        'shots':[{'start':1,'end':2,'speed':.5,'freeze':.5,'reason':'Slow the reaction'},
                 {'start':1,'end':2,'speed':2,'reason':'Replay the reaction'}],
        **changes,
    })


def test_words_follow_replay_rate_and_silent_hold():
    words=project_words(plan(),[{'text':'aha','start':1.2,'end':1.6}])
    assert [w['start'] for w in words] == pytest.approx([0.4,2.6])
    assert [w['end'] for w in words] == pytest.approx([1.2,2.8])
    assert len({w['id'] for w in words}) == 2
    assert all(not (2 <= w['start'] < 2.5) for w in words)


def test_verbose_director_metadata_does_not_reject_valid_edit():
    result = plan(rationale='Applied setup payoff. ' * 100,
                  shots=[{'start': 0, 'end': 2, 'reason': 'Keep context. ' * 100}])
    assert len(result.rationale) == 300
    assert len(result.shots[0].reason) == 180
    assert result.validate_source(3, set(), 5).duration == 2
    with pytest.raises(ValidationError):
        plan(accents=[{'start': 0, 'duration': 1, 'text': 'x' * 61, 'reason': 'Visible text must stay bounded'}])


def test_montage_default_and_persistence():
    assert WorkflowOptions().to_json() == {}
    spec=parse_workflow_request({'workflow_options':{'ai_montage':True}},'auto')
    restored=WorkflowOptions.from_json(spec.options.to_json()).for_workflow('highlights')
    assert restored.ai_montage
    assert restored.to_json()=={'ai_montage':True}


def test_render_failure_is_not_hidden(tmp_path, monkeypatch):
    import asyncio
    from src.montage import service

    source = tmp_path / 'base.mp4'
    source.write_bytes(b'completed-render')

    async def unavailable(*args, **kwargs):
        raise ValueError('invalid render')

    monkeypatch.setattr(service, 'montage_clip', unavailable)
    with pytest.raises(ValueError, match='invalid render'):
        asyncio.run(service.montage_clip_or_keep_base(
            source, [], {}, '', 60, 'original transcript', montage_mode='funny'
        ))
    assert source.read_bytes() == b'completed-render'


@pytest.mark.parametrize('change',[
    {'shots':[{'start':0,'end':float('nan'),'reason':'Invalid numeric timing'}]},
    {'shots':[{'start':0,'end':1,'speed':0,'reason':'Invalid speed'}]},
    {'shots':[{'start':2,'end':1,'reason':'Backwards source timing'}]},
    {'filter':'movie=/etc/passwd'},
])
def test_reject_unsafe_schema(change):
    with pytest.raises(ValidationError): plan(**change)


def test_validate_bounds_budget_and_missing_assets():
    with pytest.raises(ValueError): plan().validate_source(1,set(),5)
    with pytest.raises(ValueError): plan().validate_source(3,set(),2)
    with pytest.raises(ValueError):
        plan(accents=[{'start':0,'duration':1,'asset':'../../secret','reason':'Unknown asset'}]).validate_source(3,set(),5)
    with pytest.raises(ValueError):
        plan(accents=[{'start':2.9,'duration':1,'text':'oops','reason':'Past the end'}]).validate_source(3,set(),5)


def test_library_contains_real_local_material():
    assert {a['kind'] for a in library().values()} == {'sound'}
    assert all(a['path'].is_file() and a['license'] for a in library().values())


def test_overrunning_accents_are_bounded_without_changing_the_edit():
    original = plan(accents=[
        {'start': 2.8, 'duration': 1, 'text': 'End', 'reason': 'Closing emphasis'},
        {'start': 4, 'duration': 1, 'text': 'Late', 'reason': 'Outside output'},
    ])
    fixed = original.fit_accents().validate_source(3, set(), 5)
    assert fixed.shots == original.shots
    assert len(fixed.accents) == 1
    assert fixed.accents[0].duration == pytest.approx(.2)
    assert original.accents[0].duration == 1
    with pytest.raises(ValueError):
        plan(accents=[{'start': 0, 'duration': 1, 'asset': 'missing', 'reason': 'Unknown asset'}]).fit_accents().validate_source(3, set(), 5)


def test_short_render_audio_video_and_freeze(tmp_path):
    source=tmp_path/'source.mp4'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','testsrc2=size=160x240:rate=30:duration=3',
                    '-f','lavfi','-i','sine=frequency=440:sample_rate=48000:duration=3',
                    '-c:v','libx264','-c:a','aac',str(source)],check=True)
    output=tmp_path/'output.mp4'
    render_clean(source,output,plan(accents=[{'start':.2,'duration':1,'text':'Why?', 'reason':'A question at the reveal'},
                                          {'start':.2,'duration':.4,'asset':'oops','reason':'Mark the reaction'}]))
    streams=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_entries','stream=codec_type,duration','-of','json',str(output)]))['streams']
    assert {s['codec_type'] for s in streams} == {'audio','video'}
    assert all(abs(float(s['duration'])-3)<.05 for s in streams)
    # The held frame has silent source audio, and sound inserts have already ended.
    import array
    samples=array.array('f',subprocess.check_output(['ffmpeg','-v','error','-ss','2.1','-t','0.25','-i',str(output),'-vn','-f','f32le','-ac','1','-']))
    assert max(abs(x) for x in samples)<.005


@pytest.mark.parametrize('lead', [.1, -.1])
def test_audio_bridge_keeps_words_and_duration(tmp_path, lead):
    source=tmp_path/'source.mp4'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','testsrc2=size=160x240:rate=30:duration=3',
                    '-f','lavfi','-i','sine=frequency=440:sample_rate=48000:duration=3',
                    '-c:v','libx264','-c:a','aac',str(source)],check=True)
    bridge=MontagePlan.model_validate({'rationale':'Continue speech across an adjacent cut',
        'shots':[{'start':0,'end':1,'audio_bridge':lead,'reason':'Carry voice across the frame cut'},
                 {'start':1,'end':2,'reason':'Continue the same scene'}]})
    bridge.validate_source(3,set(),5)
    words=project_words(bridge,[{'start':.7,'end':.85,'text':'hello'},
                                {'start':1.2,'end':1.4,'text':'again'}])
    assert words[0]['end']==pytest.approx(.85)
    assert words[1]['start']==pytest.approx(1.2)
    output=tmp_path/'output.mp4'
    render_clean(source,output,bridge)
    streams=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_entries','stream=codec_type,duration','-of','json',str(output)]))['streams']
    assert all(abs(float(s['duration'])-2)<.05 for s in streams)


@pytest.mark.parametrize('bad_graphics', [False, True])
@pytest.mark.parametrize('unavailable', [False, True])
@pytest.mark.parametrize('hook', [None, 'Развязка'])
def test_full_montage_keeps_clean_master_and_editable_document(tmp_path, monkeypatch, bad_graphics, unavailable, hook):
    import asyncio
    from src.montage import service
    from src.editor_document import EditDocument
    source=tmp_path/'clip.mp4'
    subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','testsrc2=size=160x240:rate=30:duration=3',
                    '-f','lavfi','-i','sine=frequency=440:sample_rate=48000:duration=3',
                    '-c:v','libx264','-c:a','aac',str(source)],check=True)
    async def director(*args, **kwargs):
        if unavailable:
            raise TimeoutError('provider timeout')
        return plan(), {'test_fixture':True}
    async def critic(original,*args,**kwargs): return original, {'test_fixture':True}
    async def review(*args,**kwargs): return {'visual_ok':not bad_graphics,'graphics_bad':bad_graphics}
    monkeypatch.setattr(service,'direct',director)
    monkeypatch.setattr(service,'critique',critic)
    monkeypatch.setattr(service,'render_review',review)
    text=asyncio.run(service.montage_clip(source,[{'start':1.2,'end':1.6,'text':'ага'}],{'enabled':True},hook,5))
    assert text==('ага' if unavailable else 'ага ага')
    assert source.with_suffix('.montage.mp4').is_file()
    saved=json.loads(source.with_suffix('.source_map.json').read_text())['montage']
    doc=EditDocument.model_validate(saved['document']).validate_duration(3)
    assert doc.hookTitle==('' if bad_graphics and not unavailable else hook or '')
    assert bool(saved['stats']['render_qa'].get('rerendered_without_graphics')) == (bad_graphics and not unavailable and bool(hook))
    assert len(doc.words)==(1 if unavailable else 2)
    assert doc.captions.enabled
    if unavailable:
        assert saved['stats']['degraded']
        assert doc.words[0].start == pytest.approx(1.2)
    else:
        assert doc.words[1].start==pytest.approx(2.6)


def test_frame_sharing_defaults_to_off(monkeypatch, tmp_path):
    import asyncio
    from src.montage.director import cached_frames
    from src.montage.quality import render_review

    monkeypatch.delenv("MONTAGE_SHARE_FRAMES", raising=False)
    path = tmp_path / "never-read.mp4"
    assert cached_frames(path, 3, [], {}) == []
    assert asyncio.run(render_review(path, 3, [])) == {"skipped": "no_shared_frames"}
