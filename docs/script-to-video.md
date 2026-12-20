# Script-to-Video

See [current verification and scope](../MY_CHANGES.md). Historical test totals below refer to earlier development snapshots.

Script-to-Video is a deterministic mode within SupoClip. It takes a gameplay video,
a JSON edit plan, **one complete MP3/WAV narration track**, and optional music.
Local JSON planning and all rendering run without hosted inference. An optional Claude proposal uses the server’s Striver API key. It measures source motion and brightness locally without transcribing gameplay. Preparing
the script with Gemini and generating the narration with ElevenLabs happen outside
SupoClip.

## Optional Claude proposal

Select **Claude · suggest an edit**, enter a reusable general style and an optional video brief, supply the selected scenes and full narration,
then check materials. **Request Claude proposal** sends labeled gameplay thumbnails, script word
timings, existing scene directions and both instructions to Claude Sonnet 5.5. The general style is stored per signed-in account in this browser. The video brief overrides the style for the specific moments it addresses. External proposals are disabled by default. Each request requires confirmation. Only after reviewing the data transfer, set SCRIPT_VIDEO_ALLOW_STRIVER=true and STRIVER_API_KEY in the backend environment (or the Compose .env file) and recreate the backend. Requests go to https://strivershop.ru/claude/v1/messages. The paid step returns an editable plan. Review, download or restore
the JSON, then render locally. An unmodified proposal reuses the measured alignment; check materials again after manual JSON edits. Re-rendering a saved plan requires no Claude call.

Claude proposals enable `framing.verify_subject` for their intervals. The renderer checks local detections, recenters missed subjects and keeps one sustained close-up per beat. Uncertain intervals use the full frame. Manual JSON intervals default to exact coordinates (`verify_subject: false`).

Claude can suggest framing intervals, keyword emphasis, effects and music accents. Source ranges,
order, narration, speed, pauses, gains and synchronization stay under the original plan's control.
Times are seconds relative to the visual shot, including carry. For example:

```json
{"framing":{"mode":"adaptive","intervals":[
  {"start":1.5,"end":4,"mode":"crop","x":0.32,"end_x":0.40},
  {"start":4,"end":6,"mode":"contain"}
]}}
```

Outside the intervals the whole frame is visible. Intervals must be ordered, positive, non-overlapping,
inside the shot, and cannot be combined with a focus path. Up to 12 intervals per scene. A crop
pans smoothly between normalized source centers (left 0, right 1); omit `end_x` to hold position.
A full-frame interval preserves both participants when a narrow crop would hide the action.

## Run with the existing Compose stack

```sh
docker compose up -d --build
```

Open the usual SupoClip frontend (port `3107` in this checkout's `.env`; the Compose
fallback is `3001`), sign in, then follow **Script-to-Video** on the creation screen,
or open `/script-to-video` directly.

1. Enter a YouTube URL or upload a source video using the existing uploader.
2. Paste the JSON plan or import a `.json` file.
3. Upload the complete narration MP3/WAV. Do not divide it into scene files.
4. Optionally upload background music; set its gain using `music_volume` in JSON.
5. Choose caption font, size, color, template, word highlighting, and framing.
6. Select **Check materials and duration**. Local Whisper recognizes only the clean
   narration track. Review actual FFprobe duration, scene order, alignment confidence,
   total output duration, actual video speed and extension warnings.
7. Select **Generate Script-to-Video**. The usual task page shows progress and the
   generated clip; download, export presets and the existing manual editor work normally.

No new services, packages, runtime keys or database migrations are required. Existing
runtime configuration requirements for the other modes remain unchanged. The API
container needs the existing local Whisper installation and `WHISPER_MODEL` (or
`WHISPER_MODEL_SIZE`) setting. Its first use may download that model's official
weights. Warm the configured model before use when offline operation is required.
For slow CPU transcription, allow long requests to `/api/tasks/script-to-video/preflight`
and its backend counterpart in any external reverse proxy (up to 15 minutes).

The API and worker use the existing shared media volumes in local Compose. If the
worker runs on another machine, configure the existing `MEDIA_STORAGE=s3` bucket on
both machines: narrator/music references are persisted in that bucket before enqueueing;
API scratch paths are never the transfer mechanism in that configuration.

## Plan contract

The authoritative typed, strict Pydantic contract is
`backend/src/script_video/schema.py`; its exported JSON Schema is
`backend/src/script_video/plan.schema.json`. Unknown fields, duplicate scene IDs,
non-finite numbers, invalid ranges and times outside the source are rejected.

```json
{
  "version": 1,
  "language": "en",
  "music_volume": 0.1,
  "scenes": [
    {
      "id": "payoff",
      "source_start": "00:40",
      "source_end": "00:44",
      "narration": "This was the final move.",
      "voice_offset": 0,
      "playback_speed": 1,
      "game_volume": 0.2,
      "voice_volume": 1,
      "extend_start": "00:39",
      "extend_end": "00:47",
      "pause_before": 0,
      "pause_after": 0.4
    },
    {
      "id": "setup",
      "source_start": 10,
      "source_end": 15,
      "narration": "Here is how it started.",
      "game_volume": 0.3
    },
    {
      "id": "replay",
      "source_start": 40,
      "source_end": 44,
      "narration": "Watch the move one more time."
    }
  ]
}
```

Scene order is exactly `payoff`, `setup`, `replay`; repeated source ranges are valid.
The single narration file must speak the three `narration` strings in that order.
Times accept nonnegative seconds or `MM:SS` / `MM:SS.sss`; the seconds component is
below 60. `extend_start` and `extend_end` are absolute permitted source boundaries.
Omitting them forbids extending that edge. `playback_speed` (0.5–2) expresses the preferred video/game-audio rate. When it
cannot fit the complete selected action to speech, synchronization reports an
adjusted video rate; the voice is never retimed. Gains are linear: game 0–2 (default 0.2),
voice >0–2 (default 1), music 0–1 (default 0.1).

`voice_offset` and `pause_before` add silence before a scene's narration block;
`pause_after` adds silence after it. Game audio continues through these explicit
pauses while source frames remain available. Natural pauses and the leading/trailing
silence already in the uploaded narration are retained. `voice_file` is an optional,
ignored compatibility label in older plans; it is not a path and does not select an
additional file. One complete narration file is required.

Version-one limits: 1–100 scenes, 5000 script words, 10-minute narration/output,
100 MB per audio upload, music up to one hour. A checked preview expires after
23 hours. Changing source, JSON, voice or music requires checking again.

## Timing and subtitles

Whisper runs locally with `word_timestamps=True` and the script as its recognition
prompt. Alignment normalizes Unicode, case, punctuation and Russian `ё/е`, finds
monotonic matching blocks, and uses fuzzy spelling similarity for substitutions.
Missing/merged words use neighboring anchored spans. Confidence is reported per
scene; below 75% produces a warning. A scene boundary that cannot be placed safely
between recognized words is a blocking validation error. Repeated phrases retain
script order.

Boundaries fall in gaps between recognized words. The whole original narration
is partitioned without losing or duplicating intervals; natural pauses remain.
Each video scene fits its measured audio block plus explicitly requested silence.
Every complete selected source interval stays with its own narration. When more
frames are available inside explicit extension bounds they are used first; remaining
differences adjust video/game-audio speed only (between 0.25× and 4×), with the actual
speed shown before rendering. Narration is never accelerated or cut. A larger
mismatch blocks rendering and requests suitable footage/bounds; it does not freeze
the ending or spill accumulated speech across unrelated scenes.

Scene `voice_carry` optionally allows an explicit overlap of up to 0.3 seconds into
the next visual shot (default zero). Every cut stays within that bound of its own
narration boundary, so overlap never accumulates. The final scene cannot carry.
The form defaults to adaptive subject tracking, with the entire gameplay frame over
a blurred background when crop safety is uncertain. Full-frame fit and fixed center
crop remain selectable. Older manifests retain their saved framing choice.

Captions use the original script spelling with measured/aligned word spans. Timing
for words Whisper omitted or merged is approximate and reflected in confidence;
review low-confidence results in the existing editor. The original uploaded voice
remains the audible source; recognition does not resynthesize it.

## Architecture and reused components

- Frontend `/script-to-video`: existing `AppShell`, uploader and task page. A
  multipart proxy streams bytes instead of the generic tasks proxy's text body.
- API `/tasks/script-to-video/music`, `/preflight`, `/create`: existing signed
  user authentication, source ownership/duration checks, billing allowance guard,
  task idempotency, private `MediaStorage` and ARQ `process_video_task` queue.
- Preflight uses FFprobe and local Whisper on narration only. An owner-scoped Redis
  receipt stores the checked manifest temporarily. Accepted plans, alignments,
  caption settings and durable asset references live in PostgreSQL
  `tasks.workflow_options.script_to_video`. The existing `highlights` column value
  is retained for schema compatibility; the explicit manifest selects the independent
  worker branch before any workflow planning or source transcription.
- Worker admission, cancellation, run locking, retry endpoints, status updates and
  generated clip repository are reused. Retry reads the persisted alignment and
  does not repeat Whisper or invoke standard AI generation.
- `script_video/render.py`: FFmpeg seeks and renders one bounded source window at a
  time, then stream-copies the scenes in JSON order. This avoids buffering long
  source ranges in a shared filter graph. It applies gameplay speed/gain,
  preserves the narrator timeline, loops optional music, and creates a clean master.
  It uses the existing `EditDocument`, caption templates and `write_ass` caption export
  with face detection disabled. Output is MP4, 1080×1920, H.264, AAC.
- The existing clean montage master sidecar/document convention makes the result
  editable without recreating source analysis. The media deletion outbox expires
  abandoned inputs after 24 hours; accepted input references remain protected by
  task references and are released on task deletion.

## Verification

```sh
# Use a dedicated Postgres database, never the working application database.
cd backend
TEST_DATABASE_URL=postgresql+asyncpg://... .venv/bin/pytest \
  tests/unit/test_script_video.py tests/unit/test_script_video_api.py \
  tests/integration/test_script_video_pipeline.py
cd ../frontend
pnpm run lint
pnpm run typecheck
pnpm exec vitest run src/components/script-video-form.test.tsx src/lib/changelog.test.ts
```

Unit tests cover strict JSON import, seconds/MM:SS, order and repeated footage,
missing narrator, invalid source bounds before recognition, voice/video mismatch,
extension, bounded explicit speech carry, freeze prevention, explicit pauses, fuzzy script correction, low confidence,
word-safe boundaries, owner-scoped receipts and isolation from standard AI calls.
A real FFmpeg test checks frame colors in reversed/repeated order, narration
preservation, subtitle export, codecs, dimensions and editable sidecars.
The database-backed test exercises preflight → idempotent create → the existing
worker service → one saved clip, and verifies input retention and task deletion.

## Files changed for this mode

New files:

- `backend/src/script_video/__init__.py`
- `backend/src/script_video/schema.py`
- `backend/src/script_video/import_plan.py`
- `backend/src/script_video/plan.schema.json`
- `backend/src/script_video/alignment.py`
- `backend/src/script_video/render.py`
- `backend/src/script_video/service.py`
- `backend/src/api/routes/script_video.py`
- `backend/tests/unit/test_script_video.py`
- `backend/tests/unit/test_script_video_api.py`
- `backend/tests/unit/test_script_video_import.py`
- `backend/tests/integration/test_script_video_pipeline.py`
- `frontend/src/app/script-to-video/page.tsx`
- `frontend/src/app/api/tasks/script-to-video/[action]/route.ts`
- `frontend/src/components/script-video-form.tsx`
- `frontend/src/components/script-video-form.test.tsx`
- `docs/script-to-video.md`

Existing files extended:

- `backend/src/main.py` — register the API routes.
- `backend/src/services/task_service.py` — independent early worker dispatch and input cleanup.
- `backend/src/workers/media_cleanup.py` — retain narrator/music while tasks reference them.
- `frontend/src/components/home-app.tsx` — entry point to the new mode.
- `frontend/src/app/tasks/[id]/page.tsx` — mode badge and one-output progress.
- `frontend/src/lib/workflows.ts` — type the deterministic mode marker.
- `CHANGELOG.md` — user-visible release note.

No dependency lockfile or Compose changes are needed for this mode.

## Recorded validation — 2026-11-30

- New backend tests: **21 passed**, including PostgreSQL-backed acceptance/worker
  processing, corrupt/missing audio, actual FFmpeg exports, fractional-frame drift
  and speech carried across visual scene boundaries.
- Existing AI Montage, Funny, workflow/service and media storage regression subset:
  **320 passed**. Five existing AsyncMock coroutine warnings were emitted.
- Frontend form, changelog and existing home workflow tests: **52 passed**.
  Existing home tests emit jsdom navigation/MSW mock warnings; assertions pass.
- Full frontend ESLint and Prisma/TypeScript checks: passed. The final type check
  used `NODE_OPTIONS=--max-old-space-size=1024` after a concurrent render/check run
  was killed with exit 137.
- Real local Whisper smoke test: one synthesized English voice file, three scenes
  in nonchronological order, repeated footage, music and an explicit 0.4-second
  pause. Alignment confidence was 100% per scene. Speech carried across the first
  two cuts; the last shot held 0.75 seconds. MP4 output: 1080×1920, H.264/AAC,
  4.267 seconds (audio timeline 4.252 seconds, rounded up to an output frame).
- Browser check: the actual `/script-to-video` form renders and rejects a missing
  narrator before submitting materials.

Checks used the existing Docker containers and a separate `supoclip_script_test`
database. The database integration test uses the repository's fake queue adapter
for acceptance and calls the normal worker service directly; it does not enqueue
synthetic jobs on the working application queue. No production restart, deployment,
PR creation, or public media upload was performed.

## Importing Gemini-style recommendations

The import adapter (`backend/src/script_video/import_plan.py`) also accepts integer
scene IDs, `voice_pause_after` (alias for `pause_after`), and
`game_audio: {"enabled": true, "volume_db": -6, "focus": "..."}`. Audio dB values
are converted to linear gain; `enabled: false` mutes game audio. Conflicting alias
and canonical values, invalid ranges and duplicate IDs still fail validation.
`source_video`, `title`, `target_duration_sec` and scene `role` are descriptive import
metadata. The form uses `source_video` when its source field is empty or contains
the current SupoClip page address. An explicit different source selection wins.

Scene `effects` and `music` blocks are advisory: the importer reports that their
transitions, zoom targets, generated sound effects, music moods and per-scene music
automation are not applied. The existing caption/framing controls, playback speed,
game-audio levels and uploaded background music continue to control the output.
`target_duration_sec` cannot shorten the complete narration. Validation errors are
summarized by field instead of dumping raw Pydantic diagnostics for every scene.

## Long-source render memory regression — 2026-11-30

A 19-scene generation from a long 1080p source exhausted memory in FFmpeg's shared
video trim/concat graph (`oom_kill` increased). Speech alignment had already
completed successfully, with scene confidence between 91% and 100%.

Rendering now seeks each source window before decoding and encodes scenes
sequentially with bounded decoder/encoder threading. A concat manifest joins these
identically encoded scene files without another video encode; the original
continuous narrator track is then mixed separately. Scene progress is reported
through the existing task status mechanism. No ASR provider or LLM change is needed.

Validation: 33 backend tests passed, including actual FFmpeg timing/voice export
and a regression asserting input-side seeking for late/early/repeated source
windows. The failed real generation was retried through the existing queue and
completed all 19 scenes: 106.7 seconds, 1080×1920, H.264/AAC. FFprobe and the browser
player verified the output; the restarted worker recorded no OOM kills. Existing
generated clips were retained.

## Scene meaning and frozen ending regression — 2026-11-30

The initial automatic speech carry policy accumulated a visual lead of roughly
16 seconds across 19 short selected shots, then froze the final shot for 17.55
seconds. Playback and codec checks did not detect that semantic mismatch.

The default now anchors every complete selected source interval to its own
narration block. Extension uses only the explicitly allowed bounds, and remaining
timing differences retime video/game audio while preserving the original voice.
Unsafe speed ratios block generation instead of freezing or silently advancing
through unrelated scenes. Explicit `voice_carry` is capped at 0.3 seconds per cut
and never accumulates. Checked previews include actual video speed; outdated preview
receipts must be checked again. Full gameplay over a blurred background is now the
default framing so action at the edges remains visible.

Validation: 39 backend tests passed, including a 19-scene drift regression, no
frozen-tail behavior, keeping the complete action ending, bounded explicit carry,
and real FFmpeg tests proving that both source-frame edges survive framing.
Frontend form/changelog tests (8), full lint and TypeScript checks passed.
A separate corrected generation preserved the original for comparison. Its 19
scenes have zero planned narration/visual boundary drift and zero requested freeze,
with video speed between 0.563× and 1.244×. The rendered problem passage now shows
the fight described by the narration, and the final passage shows both characters
at the marina. Thirteen samples of the last 6.7 seconds confirmed changing gameplay
frames instead of a static tail. Browser playback and H.264/AAC 1080×1920 export
were verified at 106.7 seconds; voice text and playback speed were unchanged.

## Linear game volume and original-dialogue scenes

Imports also accept `game_audio.volume` as linear gain (0–2),
`game_audio.notes` as an advisory string, and top-level `project` / `source_url`
metadata. When linear gain and dB gain are both supplied they must agree; invalid
values remain blocking errors. Errors identify the affected scene. Free-text notes
do not automate gain changes or translate dialogue; unsupported directions are
reported before rendering.

An empty `narration` with `voice_file: null` preserves the selected original scene
and its gameplay audio at the requested speed, without consuming any narrator
samples. This supports original dialogue between spoken scenes, as well as an
original-audio intro/outro. The narrator is silent during that inserted scene and
resumes from the same word afterward. No narrator captions are fabricated for it,
and the source video is not transcribed. At least one scene must have narration
in this single-upload mode. Empty scenes cannot have voice offsets or speech carry.

Validation includes import aliases, rejected volume conflicts, narrated/silent
scene order, complete preservation of narrator intervals, and a real FFmpeg test
that checks both silent narrator samples and retained original-game audio frequency
inside the dialogue scene. The updated backend subset passed 49 tests.

Validation follow-up: 61 backend tests passed including caption timing/width
regressions. Script caption word IDs now identify scene passages so a narrator
caption cannot span an inserted original-dialogue scene; editor placement groups
retain their existing word grid. A real 20-scene generation using the alternate
JSON format completed at 98.367 seconds, H.264/AAC, 1080×1920. Original-dialogue
scenes 12, 16 and 19 retained 5, 3 and 3 seconds at normal speed respectively,
consumed zero narrator samples and had no planned freeze. Browser playback was
verified after the import fix.

## Additional external plan annotations

The importer accepts `format`, `total_scenes` and `estimated_duration_sec`.
Scene count must match the actual list; estimated duration is validated but does
not override measured speech timing. Format is descriptive: the existing export
remains vertical. `game_audio.highlight` and `ducking_during_voice` are accepted
as typed recommendations with explicit preflight warnings. Neither sound event
detection nor automatic ducking is performed; per-scene game gain is retained.
Unknown keys and invalid values still fail validation.

Validation after this import update: 71 backend tests passed (including native
FFmpeg and caption regressions) and all four changelog tests passed. The local
API was restarted with no active generation jobs, and the live changelog entry
was verified.

## Local polish and extended JSON (2026-12-01)

These optional version-one fields are specific to Script-to-Video. Existing plans
remain valid. No additional inference service or LLM call is used.

```json
{
  "version": 1,
  "music_volume": 0.18,
  "music_ducking": true,
  "scenes": [{
    "id": "action",
    "source_start": 10,
    "source_end": 60,
    "narration": "Your complete fifty-second script goes here.",
    "framing": {
      "mode": "adaptive",
      "focus": [
        {"time": 0, "x": 0.35, "width": 0.12},
        {"time": 10, "x": 0.6, "width": 0.15}
      ]
    },
    "brightness": "auto",
    "keywords": ["complete", "script"],
    "duck_game_audio": true,
    "sound_effects": [{"name": "impact", "at": 4, "volume": 0.3}],
    "music_accents": [{"at": 12, "duration": 2, "gain": 1.4}]
  }]
}
```

- Focus, effects and accent times are relative to the **visual shot** in output
  seconds, including any explicit speech carry. Coordinates and focus width are
  fractions of the source frame. Ordered focus points guide smooth horizontal
  camera movement; the full vertical extent of landscape footage is retained.
  `y` is accepted as descriptive focus metadata; vertical tracking is not applied.
- Adaptive framing detects people, vehicles, animals and other recognizable objects
  with the bundled CPU NanoDet model. It associates detections between samples by
  class, position and prominence, and protects other similarly prominent participants.
  Clear intervals can fill 9:16 within a wider shot. Wide or uncertain intervals
  retain the full frame. In shots without detections, localized motion can guide the crop.
  Explicit focus points override tracking. A scene's `contain` or `cover` overrides
  the form. Use `adaptive` or omit the scene override for automatic tracking.
- Each source window uses up to 60 sequential samples. Automatic tracking uses
  416×416 RGB samples (under 30 MiB of temporary disk per shot), other modes use
  160×90 grayscale. No runtime model download or LLM call. Static/black scenes and
  repeated source ranges and visually similar sequences at different source times generate task-page warnings. They never remove, reorder,
  replace or shorten scenes. Short shots may have too few samples for motion checks.
- Dark scenes receive bounded gamma/contrast correction with saturation unchanged;
  use `brightness: "off"` to retain deliberate darkness. Analysis cannot recover
  image details absent from the source.
- Defaults use larger, three-word, karaoke captions above platform controls. The
  existing caption renderer and aligned word times are reused. `keywords` marks
  individual script words using Unicode/case/punctuation normalization. It does
  not alter recognized timestamps. Manual caption styling still works.
- The local reproducible synthesized SFX library contains `impact`, `whoosh`,
  `riser`, `bass_hit` and `click`. WAVs are materialized once per render and reused;
  no external assets, licenses, network requests or long audio buffers are needed.
  Plans are bounded to 64 effects and 64 music accents in total.
  Effect onsets outside the shot are rejected; tails can overlap later shots and
  end at the final output boundary. Legacy `effects.sfx` string lists are mapped
  when names are recognized; unsupported free-text advice still warns.
- Music uses attack/release sidechain ducking from the actual unretimed narrator,
  global fade-in/out and smooth timed accent envelopes. Silence lets music recover.
  `music_ducking: false` disables ducking. `game_audio.ducking_during_voice: true`
  maps to `duck_game_audio`. A limiter protects the combined voice/game/music/SFX
  mix. Missing optional music is allowed; accents then have no audible effect.
- The 45–60-second target is advisory, including output pauses. The existing
  600-second hard limit remains. Narration, shot order and synchronization rules
  are unchanged. Invalid accent/focus times request a corrected plan, without
  silently moving events.
- Sequential shot masters use CRF 16; the final export uses H.264 High 4.1,
  CRF 17, 16 Mb/s VBV, 1080×1920, 30 fps, yuv420p and fast-start MP4. AAC is
  encoded at 256 kb/s / 48 kHz once and copied into the captioned export.
  Codec, dimensions and both stream durations are checked before saving a clip.
  Upload platforms may still apply their own compression.

Validation for this update (2026-12-01): 72 Script-to-Video unit/media/API
checks, one separate-PostgreSQL acceptance/worker integration check, 88 existing
montage/workflow regression checks, and eight frontend form/changelog checks pass.
ESLint and Prisma/TypeScript checks pass. Audio tests cover mono 44.1 kHz and
stereo 48 kHz music, measured ducking/recovery, SFX onsets, unchanged narrator
samples, and preserved word times. Real encoded frames verify annotated camera
movement and wide-action fallback. The actual running form was visually checked.
The existing workflow mocks emit five AsyncMock warnings in the regression suite.

### Follow-up implementation review — 2026-12-01

The review reproduced and fixed camera lag that could crop out a fast-moving
subject, inverted gain from overlapping music dips, and rejection of older
free-form `effects.sfx` objects. These objects remain advisory; use the typed
`sound_effects` field for timed effects. Music envelopes now multiply with a
bounded nonnegative gain. The smoothed camera path is checked against every
measured focus region, including samples omitted from the reduced path; unsafe
tracking preserves the full frame. Both endpoints are retained when reducing
tracking points.

Analysis uses the existing cancellable FFmpeg runner, with a 120-second limit
per scene. A timeout warns and leaves automatic framing uncertain instead of
blocking the job indefinitely. At most 864 kB of grayscale samples occupy local
scratch disk per scene; only consecutive frames enter RAM. Cancellation is
monitored during analysis as well as rendering. Game ducking also receives
consistent audio block sizes before sidechain compression.

Rechecked: **82** Script-to-Video unit/media/API tests, **one** database-backed
acceptance/worker test on the dedicated test database, **88** montage/workflow
regression tests and **eight** frontend/changelog tests pass. New tests include
actual game-audio ducking and recovery, overlapping music dips, maximum-size
focus paths, legacy SFX objects, subprocess cancellation/reaping and analysis
cancellation within the worker. Narration samples and word times remain intact.
No new dependencies, environment settings, migrations or LLM calls were added.
