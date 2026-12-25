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

## Milestone 2: timeline reader and diff

Every test starts from a timeline with known cuts, makes one known edit and compares the exact labels.

| Case | Expected | Type |
|---|---|---|
| Nothing was changed | The labels equal the plan | Live |
| Cut start or end trimmed by one frame | That edge moves one frame, everything else is equal | Live |
| Sections reordered | Kept ranges are right and the new order is recorded | Live |
| One clip cut in half, both halves kept | One kept range, no removed footage between them | Unit |
| Clip cut in half with the middle removed | Two kept ranges with the exact gap | Unit |
| Same source range used twice | Kept once, and the repeat is recorded | Unit |
| Clip at 200% and 50% speed | The full source range counts as kept, and the speed is recorded | Live |
| Reversed clip or freeze frame | Source range is never negative or empty | Live |
| Clips inside a compound clip, and one compound clip inside another | Source ranges are found at every depth, limited to the part that is visible | Live |
| 59.94 fps source, where Resolve reports the source end one frame short | No label for the missing frame | Live |
| Real trim of one frame at the end of a 59.94 fps clip | Behaves the same on every run, and the limit is documented | Live |
| Sound effect moved, replaced or deleted | One label with the old and new position, not a removal plus an unrelated addition | Unit |
| Media that is not in any configured folder | Reported as unknown, never guessed | Unit |
| PNG and green screen files | Classified by folder, including nested folders, letter case and `/` or `\` | Unit |
| File name that exists in two library folders | Classified by full path | Unit |
| Clip with Edit page keyframes, which the API cannot read | Reported as "cannot tell", never as "no animation" | Live |
| Disabled clip or disabled video track | Its footage does not count as kept | Live |
| Backup mix track, which the builder disables | Ignored, and the footage on the video track still counts as kept | Live |
| Gap of a single frame between two clips of a 60 fps source | Counts as a cut | Live |
| Clip split without removing anything, 60 and 59.94 fps source | No cut | Live |
| Project with one timeline | That timeline is read | Live |
| Project with several timelines, for example after a second build | Refused with their names, never a guess | Unit |
| Titles, generators, adjustment clips and offline media | No crash, and no footage counted as kept | Live |
| Source moved, renamed or replaced after the build | Refused or reported by name, never matched to another file | Unit |
| Timeline of another video, or an empty one | Refused | Unit |
| Timeline has a different start timecode or frame rate than the build | Same labels | Live |
| Reading a timeline | Timelines, clips and markers are the same before and after, and the user's current timeline is still open | Live |
| Several hundred clips | Finishes, and the time is recorded in the findings | Live |

**Decided**

- Disabled clips and tracks do not count as kept. None are expected apart from the backup mix.
- A project has one timeline, and that is the finished one. Every build adds a timeline, so if there
  are several, the diff stops, lists their names and asks the user to delete the extra ones.
- Any removed gap counts as a cut, however short. The missing last frame that Resolve reports for 59.94 fps
  sources is a reading error and not a gap.

## Milestone 3: reference profiler

Generated videos with known cuts, loudness and overlays give the exact answers.

| Case | Expected | Type |
|---|---|---|
| Hard cuts at known frames, including the first and last second | Every cut found within one frame | Unit |
| Video without cuts | Zero cuts, and averages do not divide by zero | Unit |
| Flash, fast motion, or fade to black | Not counted as several cuts | Unit |
| Two cuts a few frames apart | Both counted, or the minimum distance is documented | Unit |
| 24, 30, 59.94 and 60 fps copies of one video | Same metrics in seconds | Unit |
| Variable frame rate download | Times follow timestamps, not frame numbers | Unit |
| No audio, mono, or silent audio | Audio metrics are missing, not zero | Unit |
| Video shorter than one measuring window, or a damaged file | Skipped with its name, the other videos continue | Unit |
| The same video twice under two names | Counted once, or reported | Unit |
| One very long video among short ones | Does not decide the profile alone | Unit |
| Metrics compared with a manual count on your own videos | The error of each metric is written down | Manual |

## Milestone 4a: MCP server and director

### Plans and patches

| Case | Expected | Type |
|---|---|---|
| Patch based on version 3 while version 4 exists | Refused with the current version number, version 4 unchanged | Unit |
| Two patches for one version at the same moment | One is saved, the other is refused, and no version number is used twice | Unit |
| Process stops while a version is written | The previous version loads, and the next patch works | Unit |
| Process stops between saving the plan and writing the patch log | Detected on the next start, log and versions agree again | Unit |
| Invalid patch in a list of valid ones | Nothing from the list is applied | Unit |
| Patch creates an overlap, an empty range or a range past the end | Refused by the same validator as a full plan | Unit |
| Patch for an entry that was removed | Refused, never applied to its neighbor | Unit |
| Patch without any change | No new version, or a logged one. The choice is documented | Unit |
| Replaying the patch log from version 1 | Gives the newest version exactly | Unit |
| Work continues in a new chat | The state comes from files alone, and the next patch uses the right version | Unit |
| Recordings change between two chats | The old plan is refused | Unit |

### Server

| Case | Expected | Type |
|---|---|---|
| List of tools | Only `validate_plan`, `patch_plan` and `build_timeline` change anything | Unit |
| `video_id` or path with `..`, an absolute path or a device name | Refused, nothing outside the workspace is read or written | Unit |
| Missing, extra or wrongly typed arguments | Error the model can act on, and the server keeps running | Unit |
| Printed text or a warning from a library | Never reaches stdout, which carries the protocol | Unit |
| Build requested twice in a row, or during a running build | Two separate timelines, or a refusal. Never a half-built one | Unit |
| Resolve is closed, or closes during a build | Clear error, and the server answers the next call | Live |
| Index of a recording that lasts hours | Returned in parts below the token budget, with nothing missing between parts | Unit |
| Transcript contains text that reads like an instruction | Returned as plain data, and no tool runs without a request | Manual |
| Marker on the first frame, past the end, and two on one frame | First one placed, second refused, third merged or refused. Resolve hides the last two problems | Live |
| Plan with a missing style guide version or model name | Refused | Unit |

**Decide first**

- What is the token budget of one chat, and what happens when it is reached?
- May a patch change the order of recordings? The validator refuses that today.

## Milestone 4b: sound effects, scripts and style guide sync

### Sound effects and scripts

| Case | Expected | Type |
|---|---|---|
| File name that does not exist, or differs only in letter case or extension | Refused with the exact name, never replaced by a similar file | Unit |
| Two effects that overlap | Second one on another track, both complete | Live |
| Effect that starts exactly when another ends | Same track | Live |
| Effect longer than the rest of the timeline, or placed past its end | Refused, or shortened as documented | Live |
| Effect placed at a moment that a later patch cuts out | Refused or moved, never left at a wrong moment | Unit |
| Mono, 44.1 kHz and very short files | Placed at the right frame with the right length | Live |
| Many overlapping effects | Music stays the last track and stays empty | Live |
| Script with accents, emoji, or no text | Saved unchanged, or refused when empty | Unit |

### Style guide sync

| Case | Expected | Type |
|---|---|---|
| Only line endings, byte order mark or the final newline differ | Same version, no conflict | Unit |
| Text is cut off | Refused, the local file keeps its content | Unit |
| Hash does not match the text | Refused, and both hashes are shown | Unit |
| Both sides changed since the last sync | Conflict is reported, neither side is overwritten | Unit |
| Sync stops halfway | The old file is complete | Unit |
| Empty style guide | Refused | Unit |
| Same content synced twice | No new version | Unit |
| Plan made with an older style guide | Still loads and keeps its own version | Unit |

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
