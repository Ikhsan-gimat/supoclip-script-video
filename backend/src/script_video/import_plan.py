"""Translate common external edit-plan fields into the strict renderer contract."""
import json
import math
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError
from .schema import Plan, seconds


class GameAudio(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    enabled: StrictBool = True
    volume_db: float | None = Field(default=None, ge=-120, le=6.020599913279624, strict=True)
    volume: float | None = Field(default=None, ge=0, le=2, strict=True)
    notes: str | None = None
    focus: str | None = None
    highlight: str | None = None
    ducking_during_voice: StrictBool = False


def import_plan(raw: str | dict) -> tuple[Plan, list[str]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            raise ValueError('Invalid plan JSON. Check commas, quotes and brackets.') from None
    if not isinstance(raw, dict):
        raise ValueError('The edit plan must be a JSON object containing scenes.')
    payload = dict(raw)
    warnings = []
    # External plan annotations are advisory, never renderer settings.
    scene_count = payload.pop('total_scenes', None)
    estimated_duration = payload.pop('estimated_duration_sec', None)
    format_hint = payload.pop('format', None)
    if estimated_duration is not None:
        seconds(estimated_duration)
        warnings.append('estimated_duration_sec is a recommendation; actual duration follows the complete narration and explicit pauses.')
    if format_hint is not None:
        if not isinstance(format_hint, str):
            raise ValueError('format must be a descriptive string such as 9:16.')
        warnings.append('format is descriptive metadata; export uses the selected framing at 1080 x 1920.')
    # Descriptive metadata does not control the actual audio-derived render duration.
    for key in ('source_video', 'source_url', 'title', 'project', 'target_duration_sec'):
        payload.pop(key, None)
    if 'target_duration_sec' in raw:
        warnings.append('target_duration_sec is a recommendation; actual duration follows the complete narration and explicit pauses.')
    scenes = payload.get('scenes')
    effects, music, labels = [], [], False
    game_notes, highlights = [], []
    if isinstance(scenes, list):
        translated = []
        for index, original in enumerate(scenes):
            if not isinstance(original, dict):
                translated.append(original)
                continue
            scene = dict(original)
            if isinstance(scene.get('id'), int) and not isinstance(scene['id'], bool):
                scene['id'] = str(scene['id'])
            scene_id = scene.get('id', index+1)
            scene.pop('role', None)
            if 'voice_pause_after' in scene:
                pause = scene.pop('voice_pause_after')
                if 'pause_after' in scene and seconds(scene['pause_after']) != seconds(pause):
                    raise ValueError(f'Scene {scene_id}: pause_after conflicts with voice_pause_after.')
                scene['pause_after'] = pause
            if 'game_audio' in scene:
                try:
                    game = GameAudio.model_validate(scene.pop('game_audio'))
                except ValidationError as exc:
                    raise ValueError(f'Scene {scene_id}: game_audio: {validation_message(exc)}') from None
                db_gain = 10 ** ((game.volume_db if game.volume_db is not None else -14)/20)
                if game.volume is not None and game.volume_db is not None and not math.isclose(game.volume, db_gain, rel_tol=.01, abs_tol=1e-8):
                    raise ValueError(f'Scene {scene_id}: game_audio.volume conflicts with volume_db.')
                gain = 0.0 if not game.enabled else game.volume if game.volume is not None else db_gain
                if 'game_volume' in scene and not math.isclose(float(scene['game_volume']), gain, abs_tol=1e-8):
                    raise ValueError(f'Scene {scene_id}: game_volume conflicts with game_audio.')
                scene['game_volume'] = gain
                if game.notes:
                    game_notes.append(str(scene_id))
                if game.highlight or game.focus:
                    highlights.append(str(scene_id))
                if game.ducking_during_voice:
                    scene['duck_game_audio'] = True
            recommendations = scene.pop('effects', None)
            if recommendations:
                # Legacy free-text advice remains advisory. Recognized SFX become
                # typed, local effects; unsupported instructions still warn.
                if isinstance(recommendations, dict) and isinstance(recommendations.get('sfx'), list):
                    mapped = []
                    for item in recommendations['sfx']:
                        if isinstance(item, str):
                            name = item.lower().replace(' ', '_').replace('-', '_')
                            name = {'hit': 'impact', 'basshit': 'bass_hit'}.get(name, name)
                            if name in ('impact', 'whoosh', 'riser', 'bass_hit', 'click'):
                                mapped.append({'name': name})
                            else:
                                effects.append(str(scene_id))
                        elif isinstance(item, dict):
                            # Old plans could contain arbitrary descriptive objects,
                            # including unsupported timing. Keep them advisory; typed
                            # objects belong in the explicit sound_effects field.
                            effects.append(str(scene_id))
                        else:
                            effects.append(str(scene_id))
                    if mapped:
                        scene['sound_effects'] = [*scene.get('sound_effects', []), *mapped]
                    if set(recommendations)-{'sfx'}:
                        effects.append(str(scene_id))
                else:
                    effects.append(str(scene_id))
            if scene.pop('music', None):
                music.append(str(scene_id))
            labels |= bool(scene.get('voice_file'))
            translated.append(scene)
        payload['scenes'] = translated
    plan = Plan.model_validate(payload)
    if scene_count is not None and (type(scene_count) is not int or scene_count != len(plan.scenes)):
        raise ValueError('total_scenes must be an integer matching the number of scenes.')
    original_audio = [scene.id for scene in plan.scenes if not scene.narration.strip()]
    if original_audio:
        warnings.append('Scenes '+', '.join(original_audio)+': no narrator; preserve the selected gameplay and original audio. Automatic dialogue translation is not applied.')
    if game_notes:
        warnings.append('game_audio.notes are recommendations; dynamic volume changes and dialogue subtitles in free-text notes are not applied. The configured game volume remains constant per scene.')
    if highlights:
        warnings.append('game_audio.highlight / focus are recommendations (scenes '+', '.join(highlights)+'); individual sounds are not detected or enhanced automatically. The configured game volume remains constant per scene.')
    if effects:
        warnings.append('Effects recommendations are not applied for unsupported fields (scenes '+', '.join(effects)+'). Use framing and sound_effects for timed local effects; free-text transitions and zooms remain advisory.')
    if music:
        warnings.append('Per-scene music recommendations are not applied (scenes '+', '.join(music)+'). Only the uploaded background music with the plan music_volume is mixed; mood changes and music generation are unavailable.')
    if labels:
        warnings.append('voice_file labels are ignored: all scenes use the single complete narration upload.')
    return plan, warnings


def validation_message(error: ValueError) -> str:
    if not isinstance(error, ValidationError):
        return str(error)
    errors = error.errors(include_url=False, include_input=False)
    lines = []
    for item in errors[:8]:
        location = '.'.join(str(part+1) if isinstance(part, int) else part for part in item['loc']) or 'plan'
        lines.append(f"{location}: {item['msg']}")
    if len(errors) > 8:
        lines.append(f'And {len(errors)-8} more invalid fields.')
    return 'Check the edit plan:\n'+'\n'.join(lines)
