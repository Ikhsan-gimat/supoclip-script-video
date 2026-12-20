# What changed in this fork

**Maintainer:** [Ikhsan-gimat](https://github.com/Ikhsan-gimat) · **Modified:** November–December 2026 · **Public edition:** December 20, 2026

This independent fork extends [FujiwaraChoki/SupoClip at c9f5ac4b](https://github.com/FujiwaraChoki/supoclip/tree/c9f5ac4bf8a1eac596cc9ce5758134a0442c8ed6). The public history starts from that revision and groups the changes into new commits. The private development history remains separate. These changes have not been submitted to or accepted by upstream.

[Review the complete diff](https://github.com/Ikhsan-gimat/supoclip-script-video/compare/c9f5ac4bf8a1eac596cc9ce5758134a0442c8ed6...script-video) · [Development snapshot](https://github.com/Ikhsan-gimat/supoclip-script-video/commit/6771f62) · [Privacy controls](https://github.com/Ikhsan-gimat/supoclip-script-video/commit/4020329)

## Where the contribution starts

SupoClip already provided the web client, authentication, upload and YouTube ingestion, transcription infrastructure, Highlights, editor, captions, storage, workflow engine, queues and workers. My work connects new editing modes to that application.

| Problem | Implementation in this branch | What to inspect |
|---|---|---|
| A script can reorder or replay one source passage | Import scene instructions, validate fields and map a single narration track to a new timeline | [Importer](backend/src/script_video/import_plan.py), [alignment](backend/src/script_video/alignment.py), [contract](backend/src/script_video/schema.py) |
| Portrait crops can hide a second subject | Associate local detections over time, check the proposed crop and fall back to a wide composition | [Tracking](backend/src/script_video/tracking.py), [framing](backend/src/script_video/visual.py) |
| A generated edit should remain reviewable | Show measured timings and warnings, accept optional suggestions, allow restoration of the original JSON and reuse the reviewed preview | [Form](frontend/src/components/script-video-form.tsx), [API](backend/src/api/routes/script_video.py), [director](backend/src/script_video/director.py) |
| Retried jobs could create duplicate clips | Reuse the task receipt and verify the exported file against the timeline | [Worker test](backend/tests/integration/test_script_video_pipeline.py), [export checks](backend/src/script_video/quality.py) |
| A highlight may need context across shots | Add Story and Funny planning, caption timing and optional visual review | [Montage modules](backend/src/montage), [guide](docs/ai-montage.md) |

## A reproducible example

The integration test synthesizes six seconds of video and three seconds of audio. The requested shots use source seconds 4–5, 0–1 and 4–5 again. A 0.2-second pause produces a 3.2-second preview. Submitting the same receipt twice must return the same task ID. The test invokes the task service directly and checks for one completed clip and its editable master. Word timings are fixtures.

The export gate checks vertical 1080 × 1920 H.264 video, AAC audio at 48 kHz and duration differences within 120 ms. These checks cover media properties. Review narrative accuracy, missed subjects and repeated speech manually.

## Verification on the public edition

Run from the root with Python 3.11. This small check needs no model weights, server, credentials or uploaded media.

```sh
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install pydantic==2.13.3 pytest==9.0.3
cd backend
python -m pytest --noconftest -o addopts= -q tests/unit/test_script_video_import.py
```

Expected result is 32 import cases. For the larger subset use the backend development environment with FFmpeg (libass, libx264 and AAC) and ffprobe on PATH. The backend lockfile defines the CPU installation via `uv sync --frozen --extra cpu`. The recorded run used an existing isolated Python 3.11 environment.

```sh
# From backend with development dependencies active
python -m pytest --noconftest -o addopts= -q tests/unit/test_script_video*.py tests/unit/test_montage*.py tests/unit/test_ai_retry.py tests/unit/test_workflow_settings.py tests/unit/test_whisper_model_download.py
# Only with a disposable TEST_DATABASE_URL and isolated REDIS_HOST and REDIS_PORT
python -m pytest -o addopts= -q tests/integration/test_script_video_pipeline.py
```

The focused suite bypasses shared database fixtures and coverage settings. The integration test uses the normal fixtures. Use a fresh PostgreSQL database with the asyncpg driver and a dedicated Redis-compatible instance. The test writes data. Never point it at a live server.

```sh
# From frontend with Node 24 and pnpm 10.27.0
pnpm install --frozen-lockfile --ignore-scripts
pnpm exec vitest run src/lib/changelog.test.ts src/components/script-video-form.test.tsx src/lib/editor/document.test.ts src/components/editor/ai-prompt.test.tsx src/components/home-app.test.tsx
```

Local results on December 20, 2026 were 204 focused Python cases (including the 32 above), one PostgreSQL 18 / Valkey 9.2.2 integration case and 78 Vitest cases. There were OpenTelemetry deprecation and simulated browser navigation warnings. The full upstream suite, container build, live speech recognition, real provider responses and deployment remain unverified. Older test counts in development notes describe earlier snapshots.

## Data handling and redistribution

- Start with a synthetic upload, a JSON plan and local narration. Downloading video, model initialization, transcription, analytics, storage and other workflows may use the network. Inspect the deployment configuration first.
- Script-to-Video requires both server authorization and request confirmation for Striver. See [the data flow](docs/script-to-video.md). AI Montage can send transcript text to the configured provider. Frame sharing has a separate switch. Neither frame-sharing option defaults to enabled.
- Keep environment files, private plans and recordings out of Git. Generate independent random session and backend secrets. Use isolated services and review access controls before hosting.
- This edition retains the [AGPL v3 license](LICENSE) from the exact base. The current upstream branch has separate terms. The [NanoDet weights](backend/src/script_video/models/README.md) come from OpenCV Zoo under the accompanying [Apache 2.0 license](backend/src/script_video/models/LICENSE). My contribution is the integration and tracking logic. The [synthesized sounds](backend/src/montage/assets/manifest.json) have a [rebuild script](backend/src/montage/assets/build.py).
- Preserve notices when redistributing. For network use, keep the source offer visible and point it to the complete corresponding source of the deployed revision, including any further changes and build scripts. The fork footer links to this branch. Pin it to the exact deployed revision before operating a service.
