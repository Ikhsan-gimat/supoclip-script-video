import json
import pytest
from pydantic import ValidationError
from src.script_video.import_plan import import_plan, validation_message


def external_plan():
    return {'source_video': 'https://www.youtube.com/watch?v=EFLcrYJEkpc',
            'title': 'Demo gameplay', 'target_duration_sec': 87,
            'scenes': [{'id': 1, 'role': 'hook', 'source_start': 1849, 'source_end': 1854,
                        'narration': 'A demonstration.', 'voice_file': '01.mp3',
                        'voice_pause_after': 1.5,
                        'game_audio': {'enabled': True, 'volume_db': -6, 'focus': 'game sound'},
                        'effects': {'transition_out': 'whoosh', 'sfx': ['hit']},
                        'music': {'mood': 'tense', 'volume_db': -18, 'action': 'start'}}]}


def test_gemini_import_maps_supported_fields_and_explains_recommendations():
    raw = external_plan()
    original = json.dumps(raw)
    plan, warnings = import_plan(raw)
    scene = plan.scenes[0]
    assert (scene.id, scene.source_start, scene.source_end, scene.pause_after) == ('1', 1849, 1854, 1.5)
    assert scene.game_volume == pytest.approx(10**(-6/20))
    assert json.dumps(raw) == original
    assert any('Effects recommendations are not applied' in w for w in warnings)
    assert any('Per-scene music recommendations are not applied' in w for w in warnings)
    assert any('actual duration' in w for w in warnings)
    assert any('single complete narration' in w for w in warnings)


def test_disabled_game_audio_and_nonchronological_repeats():
    raw = external_plan()
    raw['scenes'] += [dict(raw['scenes'][0], id=2, source_start=52, source_end=56),
                      dict(raw['scenes'][0], id=3)]
    raw['scenes'][1]['game_audio']['enabled'] = False
    plan, _ = import_plan(raw)
    assert [s.source_start for s in plan.scenes] == [1849, 52, 1849]
    assert plan.scenes[1].game_volume == 0


@pytest.mark.parametrize('change', [
    {'pause_after': 0}, {'game_volume': 1}, {'game_audio': {'enabled': 'false'}},
    {'game_audio': {'enabled': True, 'volume_db': float('nan')}},
    {'game_audio': {'enabled': True, 'volume_db': 40}},
    {'source_end': 1}, {'soruce_start': 1},
])
def test_import_does_not_hide_conflicts_or_invalid_render_fields(change):
    raw = external_plan()
    raw['scenes'][0].update(change)
    with pytest.raises(ValueError):
        import_plan(raw)


def test_numeric_id_normalization_still_rejects_duplicates():
    raw = external_plan()
    raw['scenes'].append(dict(raw['scenes'][0], id='1'))
    with pytest.raises(ValueError, match='unique'):
        import_plan(raw)


def test_validation_message_is_bounded_without_input_dump_or_pydantic_links():
    with pytest.raises(ValidationError) as error:
        import_plan({'scenes': [{'id': str(i), 'narration': 'demo'} for i in range(19)]})
    message = validation_message(error.value)
    assert 'scenes.1.source_start' in message
    assert 'more invalid fields' in message
    assert len(message) < 1000
    assert 'https://' not in message
    assert 'input_value' not in message


def test_linear_game_volume_notes_and_project_source_url_metadata():
    raw = external_plan()
    raw['project'] = raw.pop('title')
    raw['source_url'] = raw.pop('source_video')
    raw['scenes'][0]['game_audio'] = {'enabled': True, 'volume': .5, 'notes': 'Original game dialogue'}
    raw['scenes'].append(dict(raw['scenes'][0], id=2, narration='', voice_file=None))
    plan, warnings = import_plan(raw)
    assert plan.scenes[0].game_volume == .5
    assert plan.scenes[1].narration == ''
    assert any('original audio' in w for w in warnings)
    assert any('notes are recommendations' in w for w in warnings)


@pytest.mark.parametrize('volume', [-1, 3, True, float('nan'), '0.5'])
def test_invalid_linear_game_volume_is_not_silently_accepted(volume):
    raw = external_plan()
    raw['scenes'][0]['game_audio'] = {'volume': volume}
    with pytest.raises(ValueError, match='Scene 1: game_audio'):
        import_plan(raw)


def test_conflicting_linear_and_db_game_volumes_are_rejected():
    raw = external_plan()
    raw['scenes'][0]['game_audio'] = {'volume': 1, 'volume_db': -20}
    with pytest.raises(ValueError, match='conflicts'):
        import_plan(raw)


def test_plan_annotations_and_game_sound_recommendations_do_not_block_import():
    raw = external_plan()
    raw.update(project='Demo', format='9:16', total_scenes=1, estimated_duration_sec=71)
    raw['scenes'][0]['game_audio'] = {
        'enabled': True, 'volume': .75, 'ducking_during_voice': True,
        'highlight': 'Door slam and fire',
    }
    original = json.dumps(raw)
    plan, warnings = import_plan(raw)
    assert plan.scenes[0].game_volume == .75
    assert json.dumps(raw) == original
    assert plan.scenes[0].duck_game_audio is True
    assert plan.scenes[0].sound_effects[0].name == 'impact'
    assert any('individual sounds are not detected' in w for w in warnings)
    assert any('estimated_duration_sec' in w for w in warnings)
    assert any('format is descriptive' in w for w in warnings)


@pytest.mark.parametrize('metadata', [
    {'total_scenes': 2}, {'total_scenes': True}, {'total_scenes': '1'},
    {'estimated_duration_sec': -1}, {'estimated_duration_sec': float('nan')},
    {'format': {'width': 1080}},
])
def test_invalid_plan_annotations_remain_errors(metadata):
    raw = external_plan()
    raw.update(metadata)
    with pytest.raises(ValueError):
        import_plan(raw)


@pytest.mark.parametrize('value', ['true', 1, None])
def test_ducking_recommendation_requires_boolean(value):
    raw = external_plan()
    raw['scenes'][0]['game_audio']['ducking_during_voice'] = value
    with pytest.raises(ValueError, match='Scene 1: game_audio'):
        import_plan(raw)


@pytest.mark.parametrize('effect', [
    {'type': 'whoosh', 'time': 1},
    {'name': 'custom-file', 'notes': 'external recommendation'},
    {'name': 'impact', 'at': 'after the reveal'},
    {'name': 'impact', 'at': 999999},
])
def test_legacy_descriptive_effect_objects_remain_advisory(effect):
    raw = external_plan()
    raw['scenes'][0]['effects'] = {'sfx': [effect]}
    plan, warnings = import_plan(raw)
    assert not plan.scenes[0].sound_effects
    assert any('Effects recommendations' in w for w in warnings)
