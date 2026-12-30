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
4. The user adjusts the cut in Resolve.
5. **Finish** copies that timeline and carries out the zooms, the music and the subtitles of the plan on the copy. The user completes the edit there.
6. **The diff** compares the finished timeline with the raw recordings and produces training labels.

A planner decides only these things: kept source ranges, sound effect placements (exact file names),
markers with notes, zooms, music, subtitles, and intro and voiceover scripts. Zooms, music and subtitles are added in a second step, after the user's edit. It applies no other effects.

## Rules

- Stages communicate through schema-validated files. Plans are immutable versions. Each version names the one
  before it and holds all edits of the director, so the versions are the patch log.
- Resolve changes only through `validate_plan`, `patch_plan`, `build_timeline` and the command `roughcut finish`.
- Every build exports a `.drp` backup first and creates a new timeline. It never edits an existing one.
- Dead air requires a silent mic track. In pauses over 2 seconds it also requires no notable event on the game track.
- Cuts keep 20 to 200 ms of padding, 40 ms unless the settings say otherwise.
- Every plan and training example records its schema version, style guide version and planner model.
- A plan stores the recordings it was made for, with file size and time, and builds only with those.
- Labels come from the final cut against the raw footage, never against the planner's draft.
- Evaluation splits by whole video and compares plans from the same model only.
- Media, reference videos and private data never enter the repo.

## Configuration

`config.yaml` holds what every video shares. `projects/<video_id>.yaml` holds what changes per video.
Both are ignored by git and have a committed example.

| File | Keys |
|---|---|
| `config.yaml` | `library.sfx_dir`, `library.music_dir`, `library.memes_dir`, `workspace_dir`, `youtube_dir`, `dead_air.mic_silence_db`, `dead_air.min_silence_seconds`, `dead_air.game_event_db`, `dead_air.padding_ms`, `transcription.model`, `transcription.language`, `summarizer.server`, `summarizer.model`, `local_planner.server`, `local_planner.model`, `local_planner.adapter`, `trainer.model`, `trainer.converter`, `references` |
| `projects/<video_id>.yaml` | `video_id`, `resolve_project_name`, `raw_footage_dir`, `video_dir`, `voiceover_dir`, `final_video_dir`, `recording_order`, `webcam` |

- Configured folders are read in place and never modified.
- When folders are nested, the most specific one decides a clip's type. Two roles on one folder is an error.
- `final_video_dir` may be empty or missing until the video is finished.
- Recordings sort by the timestamp in the OBS file name, then by creation time. `recording_order` overrides both.
- A 60 or 23.976 fps `.mp4` with rounded frame times (a remux from `.mkv`) is refused, because Resolve misreads its rate.
- When `recording_order` is filled, recordings it leaves out are skipped.
- `dead_air`, `transcription` and `summarizer` are optional. `youtube_dir`, `video_dir`, `voiceover_dir` and `final_video_dir` may be empty.

## Dashboard

`roughcut dashboard` serves a React page (`dashboard/`) with FastAPI (`src/roughcut/dashboard/`). It writes the same settings files a user
would write and has no storage of its own.

- It listens on 127.0.0.1 only. Requests need the right host, must come from the page itself, and changes need a header other websites
  cannot send.
- A changed settings file is checked by the normal loader before it replaces the old one. Only the changed values are rewritten.
- The ID of a video comes from the name of its video folder, with a number when it is taken. It cannot be changed, because it names the
  folder with the transcripts and plans.
- Resolve is asked in a separate process with a time limit, because a dialog in Resolve can block a call forever.
- Of the settings of Claude Desktop, only entries that start this program are looked at. The page shows the entry to add and never writes it.
- The first port from 8765 to 8769 that is free is used. A second start opens the window of the first.
- The server ends 2 minutes after the last page is closed, but not while a step runs.
- A step is a normal `roughcut` command in its own process, one at a time for all videos. What is done is read from the files and from Resolve,
  so commands typed in a terminal count too. Only the log of the last step is saved, as `last_step.json`.
- Stopping ends the step with all its child processes. Building and finishing then can leave a half finished timeline, never a changed one.
- Before a step touches Resolve, the page asks which project and timeline are open and shows them.
- `roughcut read` keeps a plan that still fits, so reading the footage again does not hide a directed plan behind a new draft.
- Deleting a video moves its settings file and its workspace folder to the Recycle Bin. The user's own folders and Resolve are not touched.

## Dead air

1. Quiet mic ranges are found by loudness. A recognized word inside one ends it, so quiet speech stays.
   Speech recognition starts many words too early and stretches some over the pause next to them. Those are first shortened to where they are heard,
   with a limit 18 dB lower so soft speech stays. Of breaths and other sound 8 dB below the normal limit, at most 0.1 s stays at
   each end of a word, unless the whole word is quiet. Then a word gets up to 0.5 s of the louder sound that touches it,
   because some are recognized too late, and a cut would clip them. The transcript keeps both the recognized and the exact times.
2. Game events are ranges clearly louder than the game track usually is. They stay, except in a pause of up to
   2 seconds, because a fast pace matters more there.
3. What remains is cut, minus the padding on each side that borders kept material.

The project must be open in Resolve. The builder never switches projects or changes project settings.
When Resolve is not running, the builder writes an `.otio` file, because `.fcpxml` loses the separate
mic and game tracks.

## Labels from the finished edit

`roughcut diff` reads the timeline that is open in Resolve and writes two files:

- `final_cut.json` holds the labels: footage kept of each recording, its order, repeats, mic audio without
  its own picture, and every clip with its kind, zoom and speed.
- `diff_report.json` compares the edit with the plan it was built from. It has a fixed maximum size and is
  used for metrics and the director, never for labels.

Rules:

- Footage counts as kept when it is on an enabled video track in an enabled clip, also inside compound clips.
- Any removed gap is a cut. Splitting a clip without removing anything is not.
  Exception: when source and timeline rates differ, or the speed was changed, a removed gap of one frame
  usually looks like a split. In a planned cut of 59.94 fps footage in a 60 fps timeline it is always missed.
  Gaps of two or more source frames are found. Inside a compound clip with changed speed, short gaps can be
  missed: up to four frames in one compound clip, and five or more when such clips are inside each other.
- Known limit: splitting a reversed compound clip that holds a reversed clip counts as a cut when the speeds
  are not exactly -100%.
- A source frame that is split between two cuts is no repeat. This happens when source and timeline rates differ.
- Footage that is only visible during a cross dissolve does not count as kept.
- The report ignores one frame at the end of a planned cut when its rate does not fit the timeline, such as
  59.94 in 60, because the builder has to round there. `final_cut.json` still holds the real frame.
- The edit is compared with the plan in the timeline name. If that plan is gone, the command stops. If the
  timeline was renamed, it warns and uses the newest plan.
- Clips are classified by folder, with the most specific folder first. Anything else is reported as unknown.
- Zoom keyframes from the Edit page and the content of Fusion clips cannot be read. The labels say so.
- A changed, moved or replaced recording is refused.
- Sound effects are compared with where their planned footage is on the finished timeline: the same file within 0.25 s is kept, within 15 s it is
  moved, and another file within 0.75 s replaces it. Everything else is removed or added.
- Voiceovers are found by their folder and transcribed. A take belongs to the script that holds at least half of its
  words, or else to the one planned within 15 s. The rewritten share is a rough value, because speech recognition
  writes some words differently, such as 20 for twenty.
- The report lists corrections that were made at least three times as ideas for the style guide. They are counts, not
  the opinion of a language model, and nothing is changed without the user.

Reading the rendered video when the timeline is gone (Demucs and Whisper) is not built yet.

## Reference profile

`roughcut profile` measures finished videos the same way, whether they are from other creators or the user.

1. PySceneDetect proposes sudden changes on small frames, so a moving game camera does not hide them.
2. Each change is compared with the frames around it. The same picture at another size is a zoom, and a
   picture that returns within a quarter of a second is a flash. If the webcam moves on as usual, it is a
   scene change inside the game. Without a webcam, a change that leaves most of the picture as it was is an
   image that pops up. The rest are cuts.
3. Demucs separates voices from the other sound. Pauses and speaking speed come from the voices, sound events
   from the rest.

- The webcam is found as the largest area that stays in place for the whole video and still moves a little.
- A sudden size change of 6% or more is a zoom. The user counts 110% as one, and measured sizes vary a little.
- A jump cut that changes the picture very little is missed, for example when only the webcam moves a bit.
- Popups are only recognized when they cover less than about half of a picture that is not dark. Others count as
  cuts when they appear and when they go.
- The webcam has to be in the same place for most of a video that is about a minute or longer, and wider than
  about 15% of the picture.
- In a video with a webcam, jump cuts in parts that only show the person can be taken for game scene changes.
- Videos that only show a person are supported, but their cuts per minute are a rough value. Jump cuts of a calm
  or distant person are often missed, and large captions can add a few cuts.
- A small change only counts when it stands out from the frames around it, so most steps of an animated title or
  end card are no cuts. Large steps, steps that are about 9 frames or more apart, and the last step can still count.
- In a video with a webcam, an animated title over the game can add a few cuts.
- Repeated frames are skipped, so a 24 fps source in a 30 fps video gives the same cuts.
- A video that ends more than half a second before the length in its file is measured with a warning.
- Two cuts less than three frames apart (at 24 to 30 frames per second) count once. So does a passage through black.
- Metrics that cannot be measured are missing, never zero.
- Within a creator, videos count by weight and not by length. The target weighs creators in the same way.
- Videos shorter than 10 seconds, damaged ones and copies of the same file are named and skipped.
- The style distance is the mean relative difference of all metrics that both sides have, from 0 to 1.

## Director

Claude Desktop starts `python -m roughcut.mcp_server`. The tools are `get_chunk_index`, `get_chunk`,
`get_frames`, `get_still`, `read_cut`, `get_sfx_library`, `get_music_library`, `get_style_policy`, `get_reference_profile`, `get_last_diff_report`, `patch_plan`, `validate_plan`,
`build_timeline`, `get_style_guide_version` and `sync_style_guide`.

- **Chapters** last about 4 minutes, or a fortieth of all footage if that is longer. They end at the longest pause
  or at a scene change nearby. Scene changes come from PySceneDetect on one frame every two seconds.
- **Summaries** come from a local model at the end of `ingest`. A chapter whose words did not change keeps its summary.
  If the model fails, ingest warns and goes on without them.
- **Blocks** are what the director edits: sentences (`rec01_seg_0012`) and gaps without speech of 2 seconds or more
  (`rec01_gap_0012` follows sentence 12). Gaps longer than 30 seconds are divided into parts with `_1`, `_2` and so on.
- **Edits** are `cut`, `keep`, `trim` and `draft`, which undoes an edit. They accept one block, a range or a chapter.
  The kept ranges are always computed again from the draft and all edits, so the order of the edits does not matter.
- Cutting a sentence also removes a short pause next to it, but never the padding of its neighbors.
- Keeping a sentence does not bring back dead air around it. Keeping a gap by its own ID brings back all of it.
- A trim falls between two words. It names the words that stay, or the seconds to remove. With `silence` it also removes
  every silence over 0.3 s inside the block and leaves the padding next to the voice. The plan stores these ranges.
- **Cuts in the middle of speech**: when the mic is never quiet within 0.03 s of a cut, `patch_plan`, `read_cut` and
  `validate_plan` name it with the nearest pauses. The plan still counts, because sometimes only one of two sentences can stay.
- **Patches** name the plan version they are based on, and an older one is refused. Entries with a problem are named
  and left out while the rest is saved, so the director only sends the wrong ones again.
- **Markers** sit on the first kept moment of their block. A marker on a block that is cut makes the plan invalid.
  Colors: blue for memes and questions, pink for zooms, purple for music, cream for subtitles, cyan for sounds the user does not own yet,
  red for scripts to record and sand for anything else. A marker of kind music is for a piece the user does not own.
- **Sound effects** start with their block, right after some words of it, or a number of seconds later. The file name has
  to be in the library. Only the sound itself is placed, without the silence around it. When a file holds several sounds,
  `part` chooses one, otherwise the first one plays. The builder uses a second track only for overlaps and ends a sound with the last picture.
- **Zooms** name a block or a range, and optionally the words or seconds they cover. `large` makes the webcam 50% of the screen
  wide, and `medium` is halfway between that and the whole picture. `detail` names a box in percent of the picture, which then fills about 60% of the screen.
  `highlight` names a tight box around a line of text or an item: the rest gets darker and it comes to the middle, up to 70% of the screen wide.
  `patch_plan` asks for a transition sound with every highlight. `get_still` shows a moment with rulers, or what a box would show. Each zoom gets a marker, and nothing else happens until `roughcut finish`.
- **Music** names a file from the library, the first and the last block it plays under, and its loudness from -30 to -20 dB (usually -25).
  It can start or stop after certain words. `stop: cut` ends it abruptly, for a silence or a reaction. A piece ends when the next one starts,
  and the same file goes on where it stopped before. `patch_plan` warns when a file is shorter than the part it should play under.
  Like zooms, music is only a marker until `roughcut finish`.
- **Subtitles** name a sentence, and optionally the words of it that are shown. `show` replaces words that were recognized wrong.
  A line takes at most 94% of the width of the picture, about 32 characters, measured by the width of its letters. A longer text is divided near its middle, at the end of a clause if there is one, and two lines are the limit.
  The plan stores the time of every word. A line of an older plan that is too wide gets smaller letters. `patch_plan` warns when some of the words are cut or two subtitles overlap.
- **Scripts** are one intro and any number of voiceovers, at most one per block. Their length is estimated from how fast
  the user speaks in the transcripts. A voiceover has room until the next words that are not cut or the next
  voiceover, and a plan with one that is more than 0.5 s too long is invalid. The builder writes them
  to a Word file in `video_dir`, one per plan version, and never replaces one, because the user may have changed it. A file older than
  its plan comes from a deleted video with the same name, so the new script gets " (2)" in its name. Each part has a number,
  and a red marker with that number shows where it is said. Without `video_dir`, the file goes to the workspace.
- `get_chunk` names the longest gaps that are cut, so one can be kept as footage for a voiceover.
- **Frames**: `get_frames` shows up to 20 stills of what the plan keeps of a chapter or a range, on one picture of about 2,500
  tokens. The director looks at every chapter before it decides, because the words alone do not say which place is shown.
- **Reading the cut**: `read_cut` lists everything the plan keeps in order and where sentences were cut. The director reads
  it like a new viewer before it builds, so no line stays without the context that explains it. It also shows every
  silence over 0.3 s that is left. Those come from the loudness of the mic, because some words are recognized much too long.
  Ingest saves the loudness in `levels/`. For older videos it is measured on the first call.
- A plan keeps the padding it was started with. A new `padding_ms` counts from the next `roughcut plan`.
- Without a plan, the first call creates the draft of the silence baseline. Running `roughcut plan` starts over.
- If a recording was transcribed again with other words, the newest plan is refused, because its IDs could mean
  other footage.
- `style_policy.json` holds the current habits, the target and the aim, which is a quarter of the way from the habits
  to the target. The habits are the average of the five newest finished videos. Without any, the aim is the target.
- An answer has at most about 14,000 characters and says how to get the rest. `director_log.jsonl` counts the characters
  and estimated tokens of every call. There is no limit per video yet.

## Zooms, music and subtitles after the user's edit

`roughcut finish` works on the timeline that is open in Resolve and uses the plan in its name.

1. A zoom, piece of music or subtitle whose marker is gone is left out. That is how the user turns one down.
2. The project is backed up and the timeline is copied. All changes happen on the copy, which is deleted if anything fails.
3. The footage of each zoom is looked up in the copy, so moved footage keeps its zoom. Footage that is there twice is zoomed the first time.
4. Every zoom is a second copy of the footage, without sound, on the video track `Zooms` directly above the footage. Tracks above it move up,
   because Resolve can only add a track at the top. The color grade is copied too.
5. The music goes on the audio track `Music`, which is added if it is missing.
6. Subtitles are Text+ titles on the new video track `Subtitles` above all others, so each one can still be changed. This opens the Edit page.
7. What was carried out loses its marker in the copy, also when only a part was possible. The others are listed with the reason.

- Zooms take 10 frames (at 60 fps) to get from the whole picture, or from the zoom right before them, to their place. They end as hard cuts.
  A zoom that goes on over a cut does not start again. The clip has its final zoom in the Inspector, and a Fusion composition only makes the
  movement, because Resolve scripts cannot set keyframes of the Edit page. The movement counts from the first frame, so it survives trimming.
- The edges of a highlight are moved to the clearest straight edges near the given box, compared over all of its frames. When a number in the text
  changes the width, the box follows. Where no edge is found, the given one stays.
- A zoom that starts or ends within 0.3 s of a cut or another zoom goes up to it.
- A zoom that starts during another one takes over until it ends, so medium, large and medium again is possible.
- The webcam stays inside the picture in any corner or at any edge. The gaps above and below it are even, unless the picture would end there.
- Not carried out: less than half a second of footage is left, the speed was changed, the clip has a Fusion effect, or the
  user has already changed its framing, such as zoom, position, crop, rotation or opacity. Keyframes from the Edit page cannot be read, so those zooms are not noticed.
- The timeline needs the shape of the recordings, such as 16:9. This only matters for zooms.
- Music plays from the first to the last moment of its footage, over cuts and over what the user added in between. When footage was moved
  more than 30 s away from the rest, only the longest part gets music.
- The level is measured on the louder side of what can be heard in the file: 95% of it is quieter than the level in the plan.
  Silence at both ends of a file is not used.
- A file that goes on in the next piece becomes one clip. When another piece starts in the middle of a longer one, the longer one
  does not come back, and it is listed.
- Music fades in and out over 10 frames (at 60 fps). An abrupt stop takes 0.05 s, so it does not click.
- Not carried out: less than two seconds are left, the file is gone or would need more than the 30 dB Resolve can add, or the user
  already has something on the music track there.
- A music track the user has turned off is turned on again, and their own clips on it are turned off instead.
- Files are not repeated. One that is too short ends early and is listed, but the same file starts again when its next part would not fit.
- Subtitles pop in within 8 frames. They start when the voice does, because recognized words often begin in the pause before them.
- Subtitles follow the mic. A line is shown from its first to its last word, for at least 0.7 s, and until the next line when that starts
  within 0.3 s. When footage is there twice, the first place where all words are heard in their order counts, for both lines.
- A line is not carried out when one of its words is cut, when the words are more than 2 s apart now, or when less than 0.3 s are left to read it.
- Subtitles are lowercase in Open Sans ExtraBold, white with a thick black outline and a shadow. They sit in the center of the bottom half of the picture (a quarter of the height), so the viewer reads them without looking far from the middle. The font has to be installed.
- `webcam` is one place for all recordings of a video. Without it, 60 stills are compared to find an area that stays in
  place, and the user confirms the result in `workspace/<video_id>/webcam.jpg`.

## Local planner

`roughcut plan --planner local_model` first saves the draft of the silence baseline, then a plan from a language model on
this computer. Without an adapter from training, its decisions are close to arbitrary.

- The model reads one part at a time: a chapter, or at most 60 rows of it. A row is a block that the draft keeps. It also
  gets the first 6,000 characters of the style guide, the sound effects, the aims and the chapter summary.
- It answers with row numbers: `cut`, `sfx` (row, seconds, file) and `voiceovers`. A JSON schema only allows rows and
  files that exist, so every answer can be used. Sounds and voiceovers on footage that is cut are left out.
- It decides about whole sentences. In a test with made-up edits, right answers gave the edit back exactly.
- It cannot bring back dead air, and for voiceovers it only marks the place.

**Training examples.** `roughcut dataset` writes one example per part of every finished edit. A block counts as cut when
less than half of what the draft kept of it is in the finished edit. The examples are always made again from the index and
`final_cut.json`, so they need no migration.

**Evaluation.** `roughcut evaluate` compares the newest valid plan of every planner and model with the finished edits.

- The newest fifth of the videos, at least one, is held out. Only these count in the table, and training skips them.
  Every training run saves which videos it learned from. If one of them is among the newest later, it is not counted either.
- Kept and cut footage is compared by seconds. A sound effect counts as right when it is the same file within 1 second, a voiceover within 5.
- Manual edits are parts cut or brought back, and sounds and voiceovers that changed. The minutes saved assume 10 seconds
  per edit compared with starting from nothing. That is an assumption, not a measurement.
- It warns when planners were run on different videos, when one planner used more than one model, and when fewer than
  three videos are held out.
- A video that shares recordings with another one is left out, so no footage is both trained on and tested with.

**Training.** `roughcut train` makes the examples again and trains an adapter (QLoRA) for the unchanged base model.

- The base model is loaded with 4 bits per weight. Only the language layers are trained, in 3 rounds with 8 examples per step.
- Training reads the same text that llama-server builds, with thinking turned off. Only the answer counts for the loss.
- Examples over 6,144 tokens are left out, the longest that fits. When the graphics memory is full, training stops,
  because Windows would otherwise continue in normal memory and become many times slower.
- The loss on the held out videos is measured before training and after each round. It never decides anything.
- The adapter is converted for llama.cpp and gets its name from the base model and the time. That name is in every plan it makes.
- MLflow keeps the settings, losses and evaluations in `workspace/training/mlflow.db`. Its telemetry is turned off, and
  training does not use the internet.

## Sound library

`roughcut library` lists the sounds in `library.sfx_dir` and `library.music_dir`, with subfolders, in
`library/sfx_library.json` and `library/music_library.json` inside the workspace. The director also gets new files without it.

- Each sound effect is divided into separate sounds wherever it is silent for more than 0.7 s. Silent means 40 dB below its loudest moment.
- The user can write a `tag` for each file there. It stays when the file is renamed or replaced.
- With the optional packages, CLAP listens to each new or changed file and writes a `suggestion`. It has to be clearly
  ahead of all other tags, because most weak guesses about voice and meme clips were wrong. In the user's library of 150 sound effects,
  37 got one, and a few of those are wrong. The director sees it with a question mark, and a `tag` replaces it.
- Only `roughcut library` listens. The scan of the director lists new files without a suggestion.
- Resolve cannot import `.ogg`, `.opus` and `.wma`, so these are named and left out.
- A damaged list stops the scan, because it holds the user's tags.

## Style guide copy

The style guide lives in a Claude skill. `sync_style_guide` stores its text in `style_guide/style_guide_snapshot.md`
inside the workspace, with a date and a version that is computed from the text. Every version is also kept in
`style_guide/versions/`. The answer shows the number of characters, the first and last line and how many lines changed,
so the user can see that nothing is missing. Plans and labels store the version that was current when they were made.

## Audio layout

| Timeline track | Content |
|---|---|
| 1 | Backup mix (disabled) |
| 2 | Mic |
| 3 | Game |
| 4 and up | Sound effects, with extra tracks only for overlaps |
| Last | Music, empty until `roughcut finish` |

## Folder structure

```
src/roughcut/
  config.py, errors.py, intervals.py, timebase.py, local_model.py, video.py, cli.py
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
| 5a | Local planner without training, training examples and evaluation | Made-up edits come back from the labels, and the table is right for them | A finished video gives examples and a table |
| 5b | Training (QLoRA) | Training, serving and evaluation run end to end on generated data | It beats the silence baseline on held-out real videos |
| 6 | Dashboard | Runs on generated data | Useful on real data |

Results from generated data show that the code works. They are never reported as model quality.

Local planner: Gemma 4 12B with 4-bit QLoRA, served by llama.cpp. Fallback: Ministral 3 8B.

Measured on the RTX 5060 Ti with 16 GB, for one example including the change of the weights:

| Tokens | Seconds | Graphics memory |
|---|---|---|
| 1,024 | 3.4 | 9.2 GB |
| 2,800 | 11.6 | 10.7 GB |
| 4,096 | 18.5 | 12.0 GB |
| 6,144 | 32.3 | 14.5 GB |
| 8,192 | - | does not fit |
