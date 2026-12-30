# davinci-resolve-co-pilot

A local-first tool that turns raw OBS recordings into a rough cut in DaVinci Resolve Studio.

**Status:** Milestones 1 to 5 are built and checked on generated clips: the dead air cutter, the
reader for finished edits, the reference profiler, the Claude Desktop connection, and the local planner with its training.
The dead air cutter has also run on 6.6 hours of real recordings. Reading them took 11 minutes and building the timeline
with 3,969 cuts another 11, with every cut on the planned frame. In a spot check of about 1.5 minutes no words were
clipped, and the pauses were tightened after that. There are no results about edit quality, because no finished edit was available.

- [Design](docs/design.md)
- [Resolve API findings](docs/m0_findings.md)
- [Test plan for later milestones](docs/test_plan.md)

## Requirements

- Windows 11
- DaVinci Resolve Studio 21.2.2 with Preferences > System > General > External scripting set to Local
- Python 3.12
- ffmpeg and ffprobe on PATH
- Node.js 22, only to build the dashboard page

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

## Dashboard

A window that sets everything up, so you do not have to edit settings files. Build its page once, and again after an update:

```bash
cd dashboard
npm install
npm run build
cd ..
roughcut dashboard
```

- **Setup** checks what the program needs, such as Resolve, ffmpeg, your folders and the connection to Claude Desktop, and says how to
  fix what is missing. Here you also choose the library folders and put a shortcut on your desktop.
- **New video** creates the settings file of a video. It is named after the video folder, and the recordings are
  listed with their problems before you save.
- **Steps** of a video run with a button: read the footage, build, finish and learn from your edit. The page shows what is done, what comes next and
  the log. One step runs at a time, and it goes on when you close the window.
- **Direct in Claude** turns a short form into a prompt to paste into Claude Desktop.
- **Webcam** finds your webcam in the recordings. Drag the box if it does not fit.

It runs on this computer only and ends about two minutes after you close its window. Your own comments in the settings files stay.
**Delete video** moves the settings, transcripts and plans of a video to the Recycle Bin. Your recordings and Resolve projects stay.

Everything below also works in a terminal.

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
| `roughcut read` | Runs `ingest`, and `plan` when there is no plan yet that fits the recordings |
| `roughcut ingest` | `chunk_index.json`: speech, silences and loud moments |
| `roughcut plan` | `plans/edit_plan_v001.json`, with a new number each time |
| `roughcut build` | A Resolve timeline from the newest plan, or from `--plan <file>` |
| `roughcut finish` | A copy of your edited timeline with the zooms, music and subtitles of the plan |
| `roughcut diff` | `final_cut.json`: what you kept and added. `diff_report.json`: how that differs from the plan |

Run `roughcut diff projects/my-video.yaml` once the edit is finished, with your final timeline open in Resolve.
The other timelines can stay. Nothing in Resolve is changed.

If too much or too little is cut, change `dead_air` in `config.yaml` and run `cut` again. Speech is
only transcribed once per recording, so repeat runs are faster.

## Let Claude direct the rough cut

Claude Desktop can review the draft, cut or keep single sentences, place your sound effects, write intro and voiceover
scripts, choose zooms, subtitles and music from your folder, leave markers with ideas (such as a sound you could add), and build the timeline.
It works through a small server on your computer and needs no API key. What Claude reads goes through your normal
Claude subscription: transcripts, chapter summaries, measurements, the names of your sound effects and music, and still pictures of your
footage, webcam included. Claude does not get the video files or any sound.

**Optional: chapter summaries.** Download the CUDA build of [llama.cpp](https://github.com/ggml-org/llama.cpp/releases)
(tested with b13712: the `llama` and `cudart` zip files for `win-cuda-13.5-x64`) and `gemma-4-E4B-it-Q4_0.gguf` from
[Hugging Face](https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF). Unpack both zip files into `local_ai/llama.cpp/`, put
the model into `local_ai/models/`. The paths in `config.example.yaml` already match. Without the model, remove `summarizer`. The model uses about 4 GB of
graphics memory while it runs. Git ignores `local_ai/`.

**Connect Claude Desktop.** In Settings > Developer > Edit Config, add this with your own paths and restart the app:

```json
{
  "mcpServers": {
    "roughcut": {
      "command": "C:/path/to/davinci-resolve-co-pilot/.venv/Scripts/python.exe",
      "args": ["-m", "roughcut.mcp_server", "--config", "C:/path/to/davinci-resolve-co-pilot/config.yaml"]
    }
  }
}
```

**For each video:**

1. Run `roughcut read projects/my-video.yaml`.
2. Open the Resolve project of the video.
3. Start a new chat, choose the model, and turn off other connectors that can edit Resolve.
4. Write, for example: "Direct the video my-video. It should be about 20 minutes long."

The intro and the voiceovers to record are saved as a Word file in the `video_dir` of the video, such as `my-video script v002.docx`. Red markers in
the timeline say where each numbered part belongs. Your changes in the file are never overwritten. Save your
recordings in the `voiceover_dir` of the video, so `roughcut diff` can compare them with the scripts.

**Add the zooms, the music and the subtitles.** Claude also writes down exact zooms: which words they cover, and whether they show your webcam (medium or
large), a detail of the game, or a highlight: one line of text or item that comes to the middle while the rest gets darker. For music, it names the file, where it starts and stops, and how loud it is. For subtitles, it names
the words. These are pink, purple and cream markers at first. Adjust the cut and delete the markers of what you do not want.
Then save, leave your timeline open in Resolve and run:

```bash
roughcut finish projects/my-video.yaml
```

This adds a new timeline with "finished" in its name and leaves yours as it is. The zooms sit on their own video track,
below your pictures and titles. Each one eases in, and you can still change its size in the Inspector. They follow the footage, also when you have moved it. Zooms that cannot be added are listed with the reason and
keep their marker, for example when their footage is cut or when you have already zoomed there. The first time, the command looks for your
webcam, saves a picture with a box around it and prints the line to add to the settings file of the video.

The music goes on the Music track and follows the footage too. It is never placed over something you already have on that track. Its loud moments
are between -30 and -20 dB, and you can change the volume of each clip as usual. Claude chooses by file name, folder and tag, because it cannot hear your music.

Subtitles are for single lines, such as punchlines, and not for everything you say. They are normal Text+ titles on the track Subtitles, in white
Open Sans ExtraBold with a black outline that pop in when you start to speak, so you can correct a word in the Inspector. Install the font
[Open Sans](https://fonts.google.com/specimen/Open+Sans) before you use them. A line whose words you have cut is left out and listed.

Every change is saved as a new plan version in `workspace/<video_id>/plans/`. To start over from the plain draft, run
`roughcut plan`. `director_log.jsonl` shows how much text each step used.

**Describe your sounds (optional).** File names are often enough. To add more, run `roughcut library` and write a
`tag` for a file in `sfx_library.json` or `music_library.json` in `workspace/library/`. Later scans keep your tags. Resolve cannot import `.ogg`,
`.opus` and `.wma`, so convert those files.

With two more packages, `roughcut library` also listens to your files and writes a `suggestion` for the sounds it
recognizes. Your own `tag` counts more, and an empty one (`""`) hides a wrong suggestion. Everything runs on your
computer. The first run downloads a model of about 600 MB.

```bash
pip install "torch>=2.14,<2.15" --index-url https://download.pytorch.org/whl/cu130
pip install -e ".[tags]"
```

**Sync the style guide.** After you change the video-director skill, start a separate chat with a cheaper model and write:
"Sync my style guide to roughcut." Compare the number of characters and the first and last line in the answer. Every plan
records which version was current.

## Plan with a local model

With `local_planner` in `config.yaml`, a language model on your computer can make the plan instead:

```bash
roughcut plan projects/my-video.yaml --planner local_model
```

Without training, its cuts are not useful. Training needs at least two finished videos for which you ran `roughcut diff`.
The newest one is never trained on, because it tests the result.
Keep the folder `workspace/training/runs/`. It records which videos a model has learned from, so `evaluate` does not test with them.

**Set up training.** It needs an NVIDIA graphics card and about 60 GB of free space during the setup:

```bash
pip install "torch>=2.14,<2.15" --index-url https://download.pytorch.org/whl/cu130
pip install -e ".[training]"
hf download google/gemma-4-12B-it --local-dir local_ai/models/gemma-4-12B-it
```

Unpack the source code of the same llama.cpp release into `local_ai/llama.cpp-source/`. Then make the smaller file that the planner uses:

```bash
python local_ai/llama.cpp-source/convert_hf_to_gguf.py local_ai/models/gemma-4-12B-it --outtype bf16 --outfile local_ai/models/gemma-4-12B-it-BF16.gguf
local_ai/llama.cpp/llama-quantize.exe local_ai/models/gemma-4-12B-it-BF16.gguf local_ai/models/gemma-4-12B-it-Q4_K_M.gguf Q4_K_M
```

You can delete the `BF16` file afterwards. Set `local_planner.model` in `config.yaml` to the `Q4_K_M` file.

**Train and compare.** Close Resolve first, because training needs up to 14.5 GB of graphics memory.
A test with 11 made-up examples took 6 minutes on an RTX 5060 Ti with 16 GB. More examples take longer.

```bash
roughcut train
roughcut evaluate
```

`train` prints the path for `local_planner.adapter` in `config.yaml`. `evaluate` compares the plans of all planners with your
finished edits. To see the history of all runs, start `mlflow ui --backend-store-uri sqlite:///workspace/training/mlflow.db`.

## Measure the style of other creators

`roughcut profile` measures finished videos: cuts, shot lengths, zooms, pauses, speaking speed and sound
effects. It needs extra packages of about 3 GB. Install the GPU version of torch first:

```bash
pip install "torch>=2.14,<2.15" --index-url https://download.pytorch.org/whl/cu130
pip install -e ".[profiler]"
```

List the creators under `references` in `config.yaml`, as shown in `config.example.yaml`. Then run:

```bash
roughcut profile
roughcut profile projects/my-video.yaml
```

The first command writes a profile per creator, `target_profile.json` and `style_policy.json`, which holds the aims for
your next video, to `workspace/references/`. The
second also measures the finished video in `final_video_dir` and writes `style_comparison.json` to the
workspace of that video. Each video is measured once, and the first run downloads the separation model.

Videos are only read, never copied or changed. The profiles hold numbers and file names.

- Scene changes inside a game are told apart from cuts by the webcam. In videos without a webcam, they count as cuts.
- Cross dissolves are not found. A cut that also starts or ends a zoom counts as a zoom.
- The time until the hook cannot be measured. Enter it as `hook_seconds` if you want it in the profile.
- "Sound events" include loud game sounds, because they cannot be told apart from sound effects.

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
scripts/run_tests.sh
python -m pytest tests/unit/test_pre_push.py
```

The first command runs every test, with several files at the same time. `python -m pytest` runs them one by one.

`tests/unit/` needs git, ffmpeg and ffprobe on PATH. It does not need Resolve, a GPU, the network, the speech
model or real footage. Test clips and repositories are created in a temporary folder.

`tests/resolve/` builds and edits timelines in the running Resolve and is skipped by default. Open Resolve without a
project, then:

```bash
ROUGHCUT_RESOLVE_TESTS=1 python -m pytest tests/resolve
```

It works in a scratch project named `ROUGHCUT_TEST_SCRATCH`, deletes it afterwards, and stops if another
project is open.

GitHub runs the tests in `tests/unit/` and builds the dashboard page after every push (`.github/workflows/tests.yml`).
The tests that need torch or Resolve are skipped there.

## Pre-push gate

`scripts/hooks/pre-push` checks every commit being pushed for media files and Resolve exports, including
files deleted in a later commit. It also blocks Python that does not compile in the pushed version.
If the repo has tests, it runs `scripts/run_tests.sh` on your working copy, so commit or stash changes before pushing.
