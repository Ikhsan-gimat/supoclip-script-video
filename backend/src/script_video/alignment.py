"""Monotonic script/Whisper alignment; never uses a language model or rewrites audio."""
from difflib import SequenceMatcher
import re
import unicodedata
import threading

_WHISPER_LOCK = threading.Lock()
from .schema import Plan


def normalize(word: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKC', word).casefold().replace('ё', 'е') if c.isalnum())


def align(plan: Plan, recognized: list[dict], duration: float) -> dict:
    words = []
    for word in recognized:
        start, end = float(word['start']), float(word['end'])
        if normalize(word['text']) and 0 <= start < end <= duration + .05:
            if words and start < words[-1]['end'] - .02:
                raise ValueError('Whisper returned overlapping words; alignment needs review')
            words.append({'text': word['text'], 'start': start, 'end': min(end, duration)})
    if not words:
        raise ValueError('No timed speech found in the narration file')
    script, owners = [], []
    narrated_scenes = [scene for scene in plan.scenes if scene.narration.strip()]
    for scene in narrated_scenes:
        tokens = [token for token in re.findall(r'\S+', scene.narration) if normalize(token)]
        if not tokens:
            raise ValueError(f'Scene {scene.id}: narration must contain words')
        script.extend(tokens)
        owners.extend([scene.id] * len(tokens))
    if len(script) > 5000 or len(words) > 6000:
        raise ValueError('Narration exceeds the 5000-word script limit')
    expected, actual = list(map(normalize, script)), [normalize(w['text']) for w in words]
    mapping, scores = {}, {}
    matcher = SequenceMatcher(None, expected, actual, autojunk=False)
    for tag, a, b, c, d in matcher.get_opcodes():
        if tag == 'equal':
            for i in range(b-a):
                mapping[a+i], scores[a+i] = c+i, 1.0
        elif tag == 'replace':
            # Anchor-delimited substitutions handle misspellings, fused words and omissions.
            for i in range(a, b):
                j = c + min(d-c-1, (i-a)*(d-c)//(b-a))
                mapping[i] = j
                scores[i] = SequenceMatcher(None, expected[i], actual[j]).ratio()
    if not mapping:
        raise ValueError('Unable to align narration with the script')
    # Deleted script words use the nearest monotonic anchor, and lower confidence.
    keys = sorted(mapping)
    for i in range(len(script)):
        if i not in mapping:
            nearest = min(keys, key=lambda key: abs(key-i))
            mapping[i], scores[i] = mapping[nearest], 0.0
    boundaries, warnings, confidence = [0.0], [], {}
    for index, scene in enumerate(narrated_scenes):
        indices = [i for i, owner in enumerate(owners) if owner == scene.id]
        confidence[scene.id] = round(sum(scores[i] for i in indices)/len(indices), 3)
        if confidence[scene.id] < .75:
            warnings.append(f'Scene {scene.id}: low text alignment confidence ({confidence[scene.id]:.0%}); review scene timing and captions.')
        if index < len(narrated_scenes)-1:
            last = mapping[indices[-1]]
            following = mapping[indices[-1]+1]
            if following <= last:
                raise ValueError(f'Scene {scene.id}: cannot locate a safe word boundary; check narration text')
            # All unmatched speech and natural pauses remain in the original audio.
            boundaries.append((words[last]['end']+words[last+1]['start'])/2)
    boundaries.append(duration)
    if any(b <= a for a, b in zip(boundaries, boundaries[1:])):
        raise ValueError('Unable to determine increasing narration scene boundaries')
    captions = []
    # Multiple script words may match one recognized word; share only its measured span.
    groups = {}
    for i, j in mapping.items():
        groups.setdefault(j, []).append(i)
    for j, indices in sorted(groups.items()):
        word = words[j]
        for k, i in enumerate(sorted(indices)):
            span = (word['end']-word['start'])/len(indices)
            captions.append({'text': script[i][:120], 'start': word['start']+span*k,
                             'end': word['start']+span*(k+1), 'scene_id': owners[i]})
    # Original-dialogue scenes consume no samples from the uploaded narrator.
    # Repeated boundaries let the renderer insert silence while preserving EVERY voice interval.
    full_boundaries, spoken_index = [0.0], 0
    for scene in plan.scenes:
        if scene.narration.strip():
            spoken_index += 1
        else:
            confidence[scene.id] = 1.0
        full_boundaries.append(boundaries[spoken_index])
    return {'boundaries': full_boundaries, 'words': captions, 'confidence': confidence, 'warnings': warnings}


def whisper_words(path, plan: Plan, model_name: str) -> list[dict]:
    # Reuse the project's cached local Whisper; no provider fallback is permitted.
    from ..media.transcription import _get_whisper_model
    with _WHISPER_LOCK:
        result = _get_whisper_model(model_name).transcribe(
            str(path), word_timestamps=True, language=plan.language,
            initial_prompt=' '.join(s.narration for s in plan.scenes)[:4000], fp16=False,
        )
    return [{'text': w['word'], 'start': w['start'], 'end': w['end']}
            for segment in result.get('segments', []) for w in segment.get('words', [])]
