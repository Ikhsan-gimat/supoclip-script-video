"""Bounded director instructions; no executable filters or arbitrary media URLs."""
from typing import Literal
from pydantic import Field, model_validator, field_validator
from ..editor_document import Model

class DirectorMetadata(Model):
    @field_validator('reason', 'rationale', mode='before', check_fields=False)
    @classmethod
    def bound_explanation(cls, value, info):
        # Explanations are metadata, never rendered text or timing instructions.
        if isinstance(value, str):
            return value.strip()[:300 if info.field_name == 'rationale' else 180]
        return value


class Shot(DirectorMetadata):
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    speed: float = Field(default=1, ge=.5, le=2)
    freeze: float = Field(default=0, ge=0, le=1.5)
    audio_bridge: float = Field(default=0, ge=-.12, le=.12)
    zoom_start: float = Field(default=1, ge=1, le=1.5)
    zoom_end: float = Field(default=1, ge=1, le=1.5)
    reason: str = Field(min_length=3, max_length=180)

    @model_validator(mode='after')
    def valid(self):
        if self.end-self.start < .1:
            raise ValueError('Shots must contain at least 0.1 seconds')
        return self

    @property
    def duration(self):
        return (self.end-self.start)/self.speed+self.freeze

class Accent(DirectorMetadata):
    start: float = Field(ge=0)
    duration: float = Field(gt=0, le=2)
    asset: str = Field(default='', max_length=80)
    text: str = Field(default='', max_length=60)
    reason: str = Field(min_length=3, max_length=180)

class MontagePlan(DirectorMetadata):
    version: Literal[1] = 1
    shots: list[Shot] = Field(min_length=1, max_length=16)
    accents: list[Accent] = Field(default_factory=list, max_length=6)
    rationale: str = Field(min_length=3, max_length=300)
    skill: Literal['cold_open','setup_payoff','escalation','reaction_replay','comedic_timing','time_compression','callback','dialogue_cut'] = 'dialogue_cut'

    @property
    def duration(self):
        return sum(s.duration for s in self.shots)

    def validate_source(self, duration: float, assets: set[str], maximum: float):
        if any(s.end > duration+.001 for s in self.shots):
            raise ValueError('Shot exceeds source duration')
        for current, following in zip(self.shots, self.shots[1:]):
            if current.audio_bridge and (
                abs(current.end-following.start) > .02 or current.speed != 1
                or following.speed != 1 or current.freeze or following.freeze
                or current.end+current.audio_bridge > duration
            ):
                raise ValueError('Audio bridges require adjacent, normal-speed source shots')
        if self.shots[-1].audio_bridge:
            raise ValueError('Final shot cannot have an audio bridge')
        for index, shot in enumerate(self.shots):
            audio_start = shot.start + (self.shots[index-1].audio_bridge if index else 0)
            audio_end = shot.end + shot.audio_bridge
            if audio_start < 0 or audio_end > duration + .001 or audio_end <= audio_start:
                raise ValueError('Audio bridge creates an invalid audio range')
        if not .5 <= self.duration <= min(maximum, duration*1.35):
            raise ValueError('Montage exceeds duration budget')
        for a in self.accents:
            if a.start+a.duration > self.duration+.001:
                raise ValueError('Accent exceeds montage duration')
            if a.asset and a.asset not in assets:
                raise ValueError('Unknown local asset')
            if not a.asset and not a.text.strip():
                raise ValueError('Empty accent')
        return self

    def fit_accents(self):
        """Bound optional overlays to output time without changing source edits."""
        accents = []
        for accent in self.accents:
            remaining = self.duration - accent.start
            if remaining < .1:
                continue
            accents.append(accent.model_copy(update={'duration': min(accent.duration, remaining)}))
        return self.model_copy(update={'accents': accents})
