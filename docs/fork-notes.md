# Script-to-Video and AI Montage

Independent fork based on [FujiwaraChoki/SupoClip at c9f5ac4b](https://github.com/FujiwaraChoki/supoclip/tree/c9f5ac4bf8a1eac596cc9ce5758134a0442c8ed6).
The original application, editor, worker, transcription infrastructure and
storage are upstream work. This branch extends them with a structured edit
plan, alignment to continuous narration, adaptive gameplay framing, an
optional reviewed AI proposal and montage modes. No upstream acceptance is claimed.

## Follow one edit

```text
source + narration + JSON → preflight → review → worker → FFmpeg → verified clip
                              ↓                     ↑
                       word alignment       scene framing and audio
```

[API routes](../backend/src/api/routes/script_video.py) validate materials.
[Script modules](../backend/src/script_video) handle timing, detection and
rendering. [The form](../frontend/src/components/script-video-form.tsx)
lets a signed-in user review the plan. [Montage](../backend/src/montage)
adds story and funny-moment planning to Highlights.

## Try it with synthetic media

Use a fresh development environment with no running SupoClip instance or existing data volumes. The upstream Compose file uses fixed container names. Start with a new private .env copied from .env.example. For each of BETTER_AUTH_SECRET, BACKEND_AUTH_SECRET and POSTGRES_PASSWORD, generate a different value locally with `openssl rand -hex 32`. Put only the generated hex in that setting. An existing database needs a coordinated password rotation. Editing .env alone does not update its roles. Check the configuration with `docker compose config --quiet`. Never publish the expanded configuration.

Follow [upstream setup](../QUICKSTART.md)
and the [workflow instructions](script-to-video.md). Start the configured
stack with `docker compose up -d --build`. Open `/script-to-video`, upload
a permitted clip, a complete narration and an edit plan, then check timing
before rendering. The default local plan does not require the paid proposal.
External proposals require server opt-in and confirmation for each request. Requesting a proposal on this branch sends sampled frames, script timing
and directions through the Striver gateway. Review provider permissions first.

For a focused check with the backend dependencies installed and FFmpeg
and ffprobe on PATH, run from the backend directory.

```bash
ffmpeg -filters 2>&1 | grep ' ass '
python -m pytest --noconftest -o addopts= -q tests/unit/test_script_video_import.py
```

A build with libass is required for subtitle rendering. This narrow check
does not exercise the database or replace the upstream suite. Use an isolated
test database for the [pipeline test](../backend/tests/integration/test_script_video_pipeline.py).
Keep local plans, exports and credentials private.

## Attribution

The [upstream license](../LICENSE) and [contribution terms](../CONTRIBUTING.md)
remain in place. The [NanoDet model](../backend/src/script_video/models/README.md)
is a third-party dependency. Review distribution and network source obligations
before sharing a build. See also [AI Montage](ai-montage.md).
