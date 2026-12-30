# Test plan

Tests for the milestones that are not built yet, plus the checks of milestone 1 that need real footage.
Milestones and their gates are defined in [design.md](design.md). Measured Resolve behavior is in
[m0_findings.md](m0_findings.md).

## How to use this file

- The Programmer reads the section of a milestone before building it. QA turns each row into a test and
  removes the row once the test exists.
- "Decide first" lists behavior the design does not settle yet. Those rows need an answer before a test
  can assert an exact value.
- **Unit** tests run without Resolve, a GPU, the network or real media. **Live** tests need Resolve and only
  run with `ROUGHCUT_RESOLVE_TESTS=1`. **Manual** checks need a person, real footage or a GPU.
- "Refused" means a clear error, exit code 1, and no change to Resolve, plans or labels.

## Milestone 1: checks that need real footage

| Case | Expected | Type |
|---|---|---|
| OBS recording in each codec you use (HEVC, AV1) | Probe and Resolve agree on frame rate and length, and the timeline builds | Manual |
| Recording remuxed by OBS itself from .mkv to .mp4 at 60 fps. Only ffmpeg remuxes were tested | Refused before transcription starts, and the command in the message repairs it | Manual |
| Recording of an hour or longer | Audio and video are still in sync at the last cut | Manual |
| Quiet, fast and overlapping speech | No clipped words at 20 random cuts | Manual |
| Steady loud game audio, then a quiet stretch with one event | The event is kept | Manual |
| Start times of the video and audio tracks in OBS .mkv files | Equal. Resolve places audio that starts 0.5 s late another 0.5 s too late, and nothing warns about it yet | Manual |
| GPU runs out of memory during transcription | Readable error, no leftover audio files | Manual |
| `.otio` file imported into a project with the right rate | Same cuts, track names and disabled backup track | Live |

## Milestone 2: checks that need a person

The other cases are covered by `tests/unit/` and `tests/resolve/test_live_diff.py`.

| Case | Expected | Type |
|---|---|---|
| Finished video, compared by hand with its raw recordings | Every kept range in `final_cut.json` is right | Manual |
| Cuts made with the razor and trim tools, in 60 and 59.94 fps projects | Same labels as the cuts the tests make through the API | Manual |
| Clip with a speed ramp | Source range is right, or a warning says it cannot be read | Manual |
| Clip with Edit page keyframes, which the API cannot read | Reported as "cannot tell", never as "no animation" | Manual |
| Adjustment clip over footage | Listed as added, and the footage below still counts once | Manual |
| Recording that is offline in Resolve while its file still exists | Named in a warning, never missing without a word | Manual |

**Decided**

- Disabled clips and tracks do not count as kept. None are expected apart from the backup mix.
- The diff reads the timeline that is open in Resolve, because every build adds one. It prints the name and warns when
  the footage is cut exactly like the plan, since that can be a timeline nobody edited.
- Any removed gap counts as a cut, however short. The missing last frame that Resolve reports for 59.94 fps
  sources is a reading error and not a gap.
  Exception: one missing source frame can be overlooked when the clip's rate differs from the timeline's or
  its speed was changed, because Resolve rounds there.
  When the speed of a compound clip was changed, up to three missing frames can be overlooked. It is more
  when the clip inside is sped up too (four at 200%), or when such compound clips are inside each other.
- Footage that is only visible during a cross dissolve does not count as kept.

## Milestone 3: checks that need a person

The other cases are covered by `tests/unit/test_profiler.py` and `tests/unit/test_profiler_picture.py`. They use
generated videos and replace Demucs and Whisper with fakes.

| Case | Expected | Type |
|---|---|---|
| Metrics compared with a manual count on your own videos | The error of each metric is written down | Manual |
| Reference video with a webcam, a facecam-only intro and a game with fast camera movement | Cuts and game scene changes are told apart | Manual |
| Speech, music and sound effects of a real video, separated by Demucs | Pauses and sound events match what you hear | Manual |

## Milestone 4a: checks that need a person

The other cases are covered by `tests/unit/` (`test_director.py`, `test_patch.py`, `test_summaries.py` and
`test_chapters.py`) and by the markers in `tests/resolve/test_live_build.py`.

| Case | Expected | Type |
|---|---|---|
| Transcript contains text that reads like an instruction | Claude treats it as footage, and no tool runs without a request | Manual |
| Resolve closes during a build | Clear error, and the server answers the next call | Manual |
| Chapter summaries of a real recording, compared with the footage | Right topic, and nothing invented | Manual |
| One real video directed in one chat | The kept parts match the user's taste, and the token count is written down | Manual |

**Decided**

- Good entries of a patch are saved, and wrong ones are named and left out.
- The order of recordings cannot be changed by a patch.
- Tokens are counted in `director_log.jsonl`. There is no limit yet.

## Milestone 4b: checks that need a person

The other cases are covered by `tests/unit/` (`test_sounds.py`, `test_scripts.py`, `test_library.py`,
`test_style_guide.py`, `test_additions.py`, `test_director.py` and `test_cli.py`) and by the sounds and scripts in
`tests/resolve/test_live_build.py` and `tests/resolve/test_live_sounds.py`.

| Case | Expected | Type |
|---|---|---|
| Your own sound effects folder, listed with `roughcut library` | Every file Resolve can play is listed, and the others are named | Manual |
| Sound effects in one directed video | They sit on the joke or reaction, and the number of them suits you | Manual |
| Scripts of one directed video, read aloud | The estimated length is about right, and the text sounds like you | Manual |
| Voiceovers recorded for a real video, then `roughcut diff` | Each take belongs to the right script | Manual |
| Style guide synced from Claude Desktop | Number of characters, first line and last line match the skill | Manual |

**Decided**

- A style guide sync always saves the new text, and warns when it is much shorter than before.
- A sync always replaces the local copy, including changes made to it by hand.

## Milestone 5: local planner and comparison

### Dataset

| Case | Expected | Type |
|---|---|---|
| One video in both the training and test set | Refused | Unit |
| Same video under another `video_id`, or a remuxed copy | Detected by its recordings | Unit |
| Parts of one long recording in different sets | Refused, because the split is by whole video | Unit |
| Examples with different schema versions | Refused or converted, never mixed silently | Unit |
| Examples with different style guide versions or planner models | Recorded per example and shown in the summary | Unit |
| Label made from the planner's draft | Refused, labels come from the final cut | Unit |
| Example longer than the context of the model | Split or skipped and counted, never cut off silently | Unit |
| Same input and seed, with files listed in another order | Same split | Unit |
| Media paths, names or other private data | Not present in the exported examples | Unit |

### Local model output

| Case | Expected | Type |
|---|---|---|
| Invalid JSON, or text around the JSON | Refused or retried a fixed number of times | Unit |
| Output cut off in the middle of a plan | Refused, never built as a shorter plan | Unit |
| Invented file name or segment ID | Refused with the invented name | Unit |
| Times with the right format outside the recording | Refused by the validator | Unit |
| Same range repeated without end | Stops at the output limit | Unit |
| Empty plan, or one that keeps everything | Empty is refused, keeping everything is valid and scored | Unit |
| llama.cpp not running, slow, or stopped halfway | Error within the time limit, no plan is saved | Unit |
| Out of GPU memory during training | Readable error, and the last checkpoint loads | Manual |
| Resolve and the model use the GPU at the same time | Error is readable, Resolve keeps its project | Manual |
| Training continued from a checkpoint | Continues at the right step | Manual |

### Evaluation

| Case | Expected | Type |
|---|---|---|
| Plans from different planner models in one comparison | Refused | Unit |
| Too few videos to judge | Reports "not enough data" instead of a winner | Unit |
| Plan equal to the final cut, and a plan with nothing in common | Best and worst possible score | Unit |
| One long and several short videos | Score per video is shown, so the long one cannot hide the others | Unit |
| Failed or refused plan | Counts as a failure, not left out of the average | Unit |
| Silence baseline on the same videos | Always part of the report | Unit |
| Test video whose labels changed after a run | Old results are marked as out of date | Unit |
| Results from generated data | Marked as a code check, never as model quality | Unit |

**Decide first**

- How many held-out videos are enough to name a winner?
- Which difference from the baseline counts as better?

## Milestone 6: optional retrieval and dashboard

| Case | Expected | Type |
|---|---|---|
| Search returns the video that is being planned or evaluated | Left out, because it would give away the answer | Unit |
| Empty library, or no good match | No result, rather than the least bad one | Unit |
| Video deleted or indexed again | Old entries are gone | Unit |
| Index built with another embedding model | Refused or rebuilt | Unit |
| Dashboard opened during a build | Reads only, and never shows half a file | Unit |
| Dashboard address | Reachable from this computer only | Unit |
| File name or transcript containing HTML | Shown as text | Unit |

## Every milestone

| Case | Expected | Type |
|---|---|---|
| Folders read in place | Size, time and number of files are the same afterwards | Unit |
| Names with spaces, accents, emoji, or a path longer than 260 characters | Work, or are refused by name | Unit |
| Disk full or folder without write permission | Readable error, older files complete | Unit |
| File from an older schema version | Refused or converted with a message | Unit |
| Project with existing timelines | They are the same after success and after failure | Live |
| Core loop without a network connection | Works once the models are downloaded | Manual |

## Zooms after the edit: checks that need a person

The other cases are covered by `test_zooms.py`, `test_finish_timeline.py` and `test_webcam.py` in `tests/unit/`, and by
`tests/resolve/test_live_finish.py`, which measures the zoomed picture that Resolve renders in HD and 4K.

| Case | Expected | Type |
|---|---|---|
| `roughcut finish` on a real edit | The zooms sit on the right moments and look good | Manual |
| Webcam search in your own recordings | The yellow box in `webcam.jpg` fits the webcam | Manual |
| Clip with zoom keyframes from the Edit page | The zoom covers them, because they cannot be read | Manual |
| Compound clip that is zoomed or cropped as a whole | The zoom ignores that, because it is not noticed | Manual |

## Highlights, music and subtitles after the edit: checks that need a person

The other cases are covered by `test_animate.py`, `test_music.py` and `test_subtitles.py` in `tests/unit/`, and by
`test_live_look.py` and `test_live_ntsc.py` in `tests/resolve/`, which measure the pictures that Resolve renders.

| Case | Expected | Type |
|---|---|---|
| Playback of an edit with many zooms and subtitles | Runs smoothly, or does after Playback > Render Cache is on | Manual |
| Subtitles while you listen | Every line starts with the voice, and is easy to read | Manual |
| Music under speech | You understand every word, and the fades sound natural | Manual |
| Highlight on text in a real game | The box fits the text on every frame | Manual |
