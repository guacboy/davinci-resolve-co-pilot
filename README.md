# davinci-resolve-co-pilot

A local-first tool that turns raw OBS recordings into a rough cut in DaVinci Resolve Studio.

**Status:** Milestone 0 (Resolve API spike) is done on generated clips. There is no usable cutter yet.

- [Design](docs/design.md)
- [Milestone 0 findings](docs/m0_findings.md)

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
pip install pytest pyyaml
git config core.hooksPath scripts/hooks
cp config.example.yaml config.yaml
cp projects/example.yaml projects/my-video.yaml
```

`config.yaml` holds your library folders. Each video gets its own file in `projects/`. Both are ignored
by git. Nothing reads them until Milestone 1.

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

`tests/unit/` needs git and ffmpeg on PATH. It does not need Resolve, a GPU, the network or real
footage. Test clips and repositories are created in a temporary folder.

## Pre-push gate

`scripts/hooks/pre-push` checks every commit being pushed for media files and Resolve exports, including
files deleted in a later commit. It also blocks Python that does not compile in the pushed version.
If the repo has tests, it runs pytest on your working copy, so commit or stash changes before pushing.
