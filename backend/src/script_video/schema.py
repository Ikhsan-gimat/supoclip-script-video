"""Public import contract and deterministic, shared preflight timing calculation."""
from __future__ import annotations

import math
import re
from typing import Annotated, Literal
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator


def seconds(value):
    if isinstance(value, str) and ':' in value:
        if not re.fullmatch(r'\d+:\d{2}(?:\.\d+)?', value.strip()):
            raise ValueError('Use seconds or MM:SS')
        minutes, remainder = value.strip().split(':')
        if float(remainder) >= 60:
            raise ValueError('Seconds in MM:SS must be below 60')
        value = int(minutes) * 60 + float(remainder)
    if isinstance(value, bool):
        raise ValueError('A time must be a number')
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValueError('Use seconds or MM:SS') from None
    if not math.isfinite(value) or value < 0:
        raise ValueError('A time must be finite and non-negative')
    return value


Time = Annotated[float, BeforeValidator(seconds, json_schema_input_type=float | str)]


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class Focus(Model):
    time: Time = 0  # Seconds relative to the rendered shot, never the narration.
    x: float = Field(ge=0, le=1)
    y: float = Field(default=0.5, ge=0, le=1)
    width: float = Field(default=0.1, gt=0, le=1)


class FramingInterval(Model):
    start: Time
    end: Time
    mode: Literal['contain', 'crop']
    x: float = Field(default=.5, ge=0, le=1)
    end_x: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode='after')
    def increasing(self):
        if self.end <= self.start:
            raise ValueError('Framing interval end must follow start')
        return self


class Framing(Model):
    verify_subject: bool = False  # Confirm proposed close-ups against local detections.
    intervals: list[FramingInterval] = Field(default_factory=list, max_length=12)
    mode: Literal['adaptive', 'contain', 'cover'] = 'adaptive'
    focus: list[Focus] = Field(default_factory=list, max_length=32)

    @model_validator(mode='after')
    def ordered(self):
        if self.intervals and (self.mode != 'adaptive' or self.focus):
            raise ValueError('Use intervals with adaptive framing and no focus path')
        if any(b.start < a.end for a, b in zip(self.intervals, self.intervals[1:])):
            raise ValueError('Framing intervals must be ordered without overlap')
        if any(b.time <= a.time for a, b in zip(self.focus, self.focus[1:])):
            raise ValueError('Focus times must be strictly increasing')
        return self


class SoundEffect(Model):
    name: Literal['impact', 'whoosh', 'riser', 'bass_hit', 'click']
    at: Time = 0
    volume: float = Field(default=0.35, ge=0, le=1)


class MusicAccent(Model):
    at: Time = 0
    duration: float = Field(default=1, gt=0, le=30)
    gain: float = Field(default=1, ge=0, le=2)


class Scene(Model):
    id: str = Field(min_length=1, max_length=80)
    source_start: Time
    source_end: Time
    narration: str = Field(max_length=5000)
    voice_file: str | None = None  # Legacy per-scene plans may retain this label; one voice track is uploaded.
    voice_offset: Time = 0
    voice_carry: Time = Field(default=0, le=0.3)  # Explicit, bounded speech overlap into the next visual shot.
    playback_speed: float = Field(default=1, ge=0.5, le=2)
    game_volume: float = Field(default=0.2, ge=0, le=2)
    voice_volume: float = Field(default=1, gt=0, le=2)
    # Optional absolute source boundaries. Only these extra frames may be used.
    extend_start: Time | None = None
    extend_end: Time | None = None
    pause_before: Time = Field(default=0, le=30)
    pause_after: Time = Field(default=0, le=30)
    framing: Framing | None = None
    brightness: Literal['auto', 'off'] = 'auto'
    sound_effects: list[SoundEffect] = Field(default_factory=list, max_length=12)
    music_accents: list[MusicAccent] = Field(default_factory=list, max_length=12)
    keywords: list[str] = Field(default_factory=list, max_length=30)
    duck_game_audio: bool = False

    @model_validator(mode='after')
    def bounds(self):
        if self.source_end <= self.source_start:
            raise ValueError('source_end must follow source_start')
        if self.extend_start is not None and self.extend_start > self.source_start:
            raise ValueError('extend_start must be at or before source_start')
        if self.extend_end is not None and self.extend_end < self.source_end:
            raise ValueError('extend_end must be at or after source_end')
        if not self.narration.strip() and (self.voice_offset or self.voice_carry):
            raise ValueError('A scene without narration cannot have voice_offset or voice_carry')
        if self.voice_offset > 600:
            raise ValueError('voice_offset exceeds 600 seconds')
        return self


class Plan(Model):
    version: int = Field(default=1, ge=1, le=1)
    scenes: list[Scene] = Field(min_length=1, max_length=100)
    music_volume: float = Field(default=0.1, ge=0, le=1)
    language: str | None = Field(default=None, pattern=r'^[a-z]{2}$')
    music_ducking: bool = True

    @model_validator(mode='after')
    def unique_ids(self):
        if len({s.id for s in self.scenes}) != len(self.scenes):
            raise ValueError('Scene IDs must be unique')
        if not any(scene.narration.strip() for scene in self.scenes):
            raise ValueError('At least one scene must contain narration in single-track mode')
        if self.scenes[-1].voice_carry:
            raise ValueError('The final scene cannot carry narration into another shot')
        if sum(len(s.narration.split()) for s in self.scenes) > 5000:
            raise ValueError('Narration exceeds the 5000-word script limit')
        if sum(len(s.sound_effects) for s in self.scenes) > 64:
            raise ValueError('Use at most 64 local sound effects per plan')
        if sum(len(s.music_accents) for s in self.scenes) > 64:
            raise ValueError('Use at most 64 music accents per plan')
        return self


class Timing(Model):
    id: str
    source_start: float
    source_end: float
    audio_duration: float
    voice_start: float
    duration: float
    freeze: float
    output_start: float
    video_start: float
    video_duration: float
    carry: float
    effective_speed: float


class Preview(Model):
    duration: float
    scenes: list[Timing]
    warnings: list[str]


def validate_source(plan: Plan, source_duration: float) -> None:
    if not math.isfinite(source_duration) or source_duration <= 0:
        raise ValueError('Invalid source duration')
    for scene in plan.scenes:
        end = scene.extend_end if scene.extend_end is not None else scene.source_end
        if end > source_duration+.001:
            raise ValueError(f'Scene {scene.id}: timecode exceeds source duration ({source_duration:.3f}s)')


def synchronize(plan: Plan, source_duration: float, audio_durations: dict[str, float]) -> Preview:
    """Lock complete source actions to their narration without cumulative drift or freezes."""
    validate_source(plan, source_duration)
    if not math.isfinite(source_duration) or source_duration <= 0:
        raise ValueError('Invalid source duration')
    warnings, timings, cursor = [], [], 0.0
    previous_carry = 0.0
    for scene in plan.scenes:
        lo = scene.extend_start if scene.extend_start is not None else scene.source_start
        hi = scene.extend_end if scene.extend_end is not None else scene.source_end
        if hi > source_duration + .001 or lo < 0:
            raise ValueError(f'Scene {scene.id}: timecode exceeds source duration ({source_duration:.3f}s)')
        audio = audio_durations.get(scene.id)
        if audio is None:
            raise ValueError(f'Scene {scene.id}: missing aligned narration')
        narrated = bool(scene.narration.strip())
        if not math.isfinite(audio) or audio < 0 or (narrated and audio == 0) or (not narrated and audio != 0):
            raise ValueError(f'Scene {scene.id}: invalid audio duration')
        voice_start = scene.voice_offset + scene.pause_before if narrated else 0
        required = (voice_start + audio + scene.pause_after if narrated else
                    (scene.source_end-scene.source_start)/scene.playback_speed + scene.pause_before + scene.pause_after)
        video_duration = required + previous_carry - scene.voice_carry
        if min(required, video_duration) < 1/30:
            raise ValueError(f'Scene {scene.id}: narration block is shorter than one output frame')
        start, end = scene.source_start, scene.source_end
        base = (end-start)/scene.playback_speed
        missing = max(0, video_duration-base)*scene.playback_speed
        extra_end = min(missing, hi-end)
        end += extra_end
        start -= min(missing-extra_end, start-lo)
        # Preserve the COMPLETE selected action and lock its shot to this narration block.
        # Retiming is video/game-audio only. No cumulative borrowing or terminal freeze.
        speed = (end-start)/video_duration
        if not .25 <= speed <= 4:
            raise ValueError(f'Scene {scene.id}: synchronizing needs video speed {speed:.2f}x. '
                             'Supply more suitable footage or adjust allowed source bounds; '
                             'narration will not be cut and a freeze will not be inserted.')
        if abs(speed-scene.playback_speed) > .02:
            warnings.append(f'Scene {scene.id}: retime video from {scene.playback_speed:.2f}x '
                            f'to {speed:.2f}x to keep the complete source action with its narration.')
        elif video_duration > base+.05:
            warnings.append(f'Scene {scene.id}: extend within allowed source bounds to match narration.')
        if scene.voice_carry:
            warnings.append(f'Scene {scene.id}: explicit {scene.voice_carry:.2f}s speech overlap into the next shot.')
        timings.append(Timing(id=scene.id, source_start=start, source_end=end, audio_duration=audio,
                              voice_start=voice_start, duration=required, freeze=0, output_start=cursor,
                              video_start=cursor-previous_carry, video_duration=video_duration,
                              carry=scene.voice_carry, effective_speed=speed))
        previous_carry = scene.voice_carry
        cursor += required
    if cursor > 600:
        raise ValueError('The assembled video must be at most 600 seconds')
    if not 45 <= cursor <= 60:
        warnings.append(f'Output duration {cursor:.2f}s is outside the 45–60s target. '
                        'The complete narration and scene plan are preserved.')
    for i, timing in enumerate(timings):
        scene = plan.scenes[i]
        if any(effect.at >= timing.video_duration for effect in scene.sound_effects):
            raise ValueError(f'Scene {scene.id}: sound effect starts outside the shot')
        if any(a.at+a.duration > timing.video_duration+.001 for a in scene.music_accents):
            raise ValueError(f'Scene {scene.id}: music accent exceeds the shot')
        if scene.framing and any(v.end > timing.video_duration+1e-6 for v in scene.framing.intervals):
            raise ValueError(f'Scene {scene.id}: framing interval exceeds the shot')
        if scene.framing and any(f.time > timing.video_duration for f in scene.framing.focus):
            raise ValueError(f'Scene {scene.id}: focus time exceeds the shot')
        for earlier in timings[:i]:
            overlap = min(earlier.source_end, timing.source_end)-max(earlier.source_start, timing.source_start)
            if overlap > 0.8*min(earlier.source_end-earlier.source_start, timing.source_end-timing.source_start):
                warnings.append(f'Scene {scene.id}: repeats footage from {earlier.id}; review intentional replay.')
                break
    return Preview(duration=cursor, scenes=timings, warnings=warnings)
