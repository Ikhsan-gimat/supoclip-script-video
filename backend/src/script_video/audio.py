"""Local, reproducible effect library and bounded audio envelopes. No downloads."""
import math
import random
import struct
import wave
from pathlib import Path


DURATIONS = {'impact': .45, 'whoosh': .65, 'riser': 1.5, 'bass_hit': .6, 'click': .08}


def materialize_effect(name: str, directory: Path) -> Path:
    if name not in DURATIONS:
        raise ValueError('Unknown local sound effect')
    path = directory/f'sfx-{name}.wav'
    if path.exists():
        return path
    rate, duration = 48000, DURATIONS[name]
    rng = random.Random(name)
    with wave.open(str(path), 'wb') as output:
        output.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        # Stream small blocks rather than allocating a complete sample array.
        for start in range(0, int(rate*duration), 1024):
            block = []
            for i in range(start, min(start+1024, int(rate*duration))):
                t = i/rate
                u = t/duration
                if name in ('impact', 'bass_hit'):
                    value = math.sin(2*math.pi*(65*t+35*duration*(1-math.exp(-t/duration))))*math.exp(-7*u)
                    if name == 'impact':
                        value = .7*value+.3*rng.uniform(-1, 1)*math.exp(-16*u)
                elif name in ('whoosh', 'riser'):
                    value = rng.uniform(-1, 1)*math.sin(math.pi*u)**2
                    if name == 'riser':
                        value = .5*value+.5*math.sin(2*math.pi*(180*t+450*t*t))*u*(1-u)*4
                else:
                    value = rng.uniform(-1, 1)*math.exp(-10*u)
                # Short onset/release suppress hard sample discontinuities.
                value *= min(1, t/.005, (duration-t)/.015)
                block.append(struct.pack('<h', int(max(-1, min(1, value))*.7*32767)))
            output.writeframesraw(b''.join(block))
    return path


def music_envelope(plan, preview) -> str:
    expression = '1'
    for scene, timing in zip(plan.scenes, preview.scenes):
        for accent in scene.music_accents:
            start = timing.video_start+accent.at
            end = start+accent.duration
            ramp = min(.2, accent.duration/2)
            # Linear ramps are volume envelopes, not changes to any media timestamps.
            expression += (f'*(1+({accent.gain}-1)*max(0,min(1,min((t-{start:.6f})/{ramp:.6f},'
                           f'({end:.6f}-t)/{ramp:.6f}))))')
    # Overlapping dips multiply rather than subtract into a negative gain.
    return f'clip({expression},0,2)'
