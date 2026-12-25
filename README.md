# davinci-resolve-co-pilot

A local-first tool that turns raw OBS recordings into a rough cut in DaVinci Resolve Studio.

**Status:** The dead air cutter (milestone 1) and the reader for finished edits (milestone 2) are built and
checked on generated clips. Neither has been tried on real footage yet, so expect to tune the silence settings.

- [Design](docs/design.md)
- [Resolve API findings](docs/m0_findings.md)
- [Test plan for later milestones](docs/test_plan.md)

## Requirements

- Windows 11
- DaVinci Resolve Studio 21.2.2 with Preferences > System > General > External scripting set to Local
- Python 3.12
- ffmpeg and ffprobe on PATH

No Resolve environment variables are needed.

## Setup

```bash
py -3.12 -m venv .venv
source .venv/Scripts/activate
pip install -e ".[dev]"
git config core.hooksPath scripts/hooks
cp config.example.yaml config.yaml
cp projects/example.yaml projects/my-video.yaml
```

`config.yaml` holds your library folders and cutting settings. Each video gets its own file in
`projects/`. Both are ignored by git.

Speech recognition runs on an NVIDIA GPU, using a CUDA library that Resolve installs in its default
folder. Without it, the processor is used and takes much longer. The first run downloads the speech
model (about 1.6 GB). After that, everything works offline.

## Cut the dead air from a video

1. Record in OBS with three audio tracks: mic and game mix, mic, game. Keep the `.mkv` files as they are:
   a 60 fps recording remuxed to `.mp4` is refused, because Resolve reads its frame rate wrong.
2. Fill in `projects/my-video.yaml`.
3. Open that project in Resolve. For 59.94 fps recordings, set the project frame rate to 59.94 first.
4. Run:

```bash
roughcut cut projects/my-video.yaml
```

This creates a new timeline and leaves your existing ones alone. A project backup is saved in the
workspace folder before anything changes. A brand new project has to be saved once in Resolve before that works. If Resolve is closed, you get an `.otio` file to import.

The steps also run one at a time:

| Command | Result in `workspace/<video_id>/` |
|---|---|
| `roughcut ingest` | `chunk_index.json`: speech, silences and loud moments |
| `roughcut plan` | `plans/edit_plan_v001.json`, with a new number each time |
| `roughcut build` | A Resolve timeline from the newest plan, or from `--plan <file>` |
| `roughcut diff` | `final_cut.json`: what you kept and added. `diff_report.json`: how that differs from the plan |

Run `roughcut diff projects/my-video.yaml` once the edit is finished, with its project open in Resolve. The
project may hold only the finished timeline, so delete the others first. Nothing in Resolve is changed.

If too much or too little is cut, change `dead_air` in `config.yaml` and run `cut` again. Speech is
only transcribed once per recording, so repeat runs are faster.

## Run the Resolve spike

Open Resolve with no project loaded, then:

```bash
python spikes/m0_resolve_api/make_media.py
python spikes/m0_resolve_api/spike.py
python spikes/m0_resolve_api/check_renders.py
```

The spike works in a scratch project named `ROUGHCUT_M0_SCRATCH` and deletes it afterwards. It refuses to
start if another project is open. To rerun part of it, add step names, for example `spike.py markers`.

## Run the tests

With the virtual environment active:

```bash
python -m pytest
python -m pytest tests/unit/test_pre_push.py
```

`tests/unit/` needs git, ffmpeg and ffprobe on PATH. It does not need Resolve, a GPU, the network, the speech
model or real footage. Test clips and repositories are created in a temporary folder.

`tests/resolve/` builds and edits timelines in the running Resolve and is skipped by default. Open Resolve without a
project, then:

```bash
ROUGHCUT_RESOLVE_TESTS=1 python -m pytest tests/resolve
```

It works in a scratch project named `ROUGHCUT_TEST_SCRATCH`, deletes it afterwards, and stops if another
project is open.

## Pre-push gate

`scripts/hooks/pre-push` checks every commit being pushed for media files and Resolve exports, including
files deleted in a later commit. It also blocks Python that does not compile in the pushed version.
If the repo has tests, it runs pytest on your working copy, so commit or stash changes before pushing.
