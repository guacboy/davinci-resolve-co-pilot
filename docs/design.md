# Design: rough-cut co-pilot for DaVinci Resolve Studio

Turns raw OBS recordings into a rough cut in Resolve, then learns from the finished edit.
Everything runs locally. The core loop makes no paid API calls.

## How it works

1. **Ingest** reads the recordings and writes a chunk index: speech, loudness and silence per segment.
2. **A planner** writes `edit_plan.json`. All planners share the same schema:
   - silence-only baseline
   - Claude Desktop, connected through this project's MCP server
   - fine-tuned local model
3. **The builder** validates the plan and creates a new Resolve timeline from it.
4. The user finishes the edit in Resolve.
5. **The diff** compares the finished timeline with the raw recordings and produces training labels.

A planner decides only these things: kept source ranges, sound effect placements (exact file names),
markers with notes, and intro and voiceover scripts. It never places music or applies effects.

## Rules

- Stages communicate through schema-validated files. Plans are immutable versions with a patch log.
- Resolve changes only through `validate_plan`, `patch_plan` and `build_timeline`.
- Every build exports a `.drp` backup first and creates a new timeline. It never edits an existing one.
- Dead air requires a silent mic track and no notable event on the game track.
- Cuts keep 100 to 200 ms of padding.
- Every plan and training example records its schema version, style guide version and planner model.
- Labels come from the final cut against the raw footage, never against the planner's draft.
- Evaluation splits by whole video and compares plans from the same model only.
- Media, reference videos and private data never enter the repo.

## Configuration

`config.yaml` holds what every video shares. `projects/<video_id>.yaml` holds what changes per video.
Both are ignored by git and have a committed example.

| File | Keys |
|---|---|
| `config.yaml` | `library.sfx_dir`, `library.music_dir`, `library.png_dir`, `library.green_screen_dir`, `workspace_dir` |
| `projects/<video_id>.yaml` | `video_id`, `resolve_project_name`, `raw_footage_dir`, `voiceover_dir`, `final_video_dir`, `recording_order` |

- Configured folders are read in place and never modified.
- When folders are nested, the most specific one decides a clip's type. Two roles on one folder is an error.
- `final_video_dir` may be empty or missing until the video is finished.
- Recordings sort by the timestamp in the OBS file name, then by creation time. `recording_order` overrides both.

## Audio layout

| Timeline track | Content |
|---|---|
| 1 | Backup mix (disabled) |
| 2 | Mic |
| 3 | Game |
| 4 and up | Sound effects, with extra tracks only for overlaps |
| Last | Music, left empty for the user |

## Folder structure

```
src/roughcut/
  config.py, timebase.py, cli.py
  schemas/  media/  ingest/  profiler/  planners/  plan/
  resolve/     only bridge.py imports DaVinciResolveScript
  diff/  mcp_server/  training/  evaluation/
projects/      one settings file per video
spikes/        throwaway experiments, never imported by src
workspace/     generated files, ignored by git
```

## Milestones

Real footage comes after all milestones are coded, so each one has two gates. "Built" is checked with
generated media. "Proven" needs real videos and stays open until then.

| # | Milestone | Built when | Proven when |
|---|---|---|---|
| 0 | Resolve API spike | Findings file has a chosen path for each question | One real OBS file repeats the results |
| 1 | Dead air cutter | A generated multi-recording video builds in sync with the expected cuts | A real video has no clipped words in a spot check |
| 2 | Timeline reader and diff | Known edits to a generated timeline are recovered exactly | Labels from a finished video match a manual check |
| 3 | Reference profiler | Metrics match generated videos with known cuts | Each metric has a measured error on the user's videos |
| 4a | MCP server and director | A plan round trip works on generated footage | One real video is directed in one chat within the token budget |
| 4b | Director extras: sound effects, scripts, style guide sync | Placement and sync work on generated files | A published video used them |
| 5 | Local planner (QLoRA) and comparison | Training, serving and evaluation run end to end on generated data | It beats the silence baseline on held-out real videos |
| 6 | Optional retrieval and dashboard | Runs on generated data | Useful on real data |

Results from generated data show that the code works. They are never reported as model quality.

Local planner: Gemma 4 12B with 4-bit QLoRA, served by llama.cpp. Fallback: Ministral 3 8B.
Measure peak video memory with one training step before starting milestone 5.
