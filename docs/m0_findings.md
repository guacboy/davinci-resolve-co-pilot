# Milestone 0 findings: Resolve scripting API

Tested on Windows 11 with Resolve Studio 21.2.2.9, using generated clips in a scratch project.
Each test frame carries its frame number as a barcode and each audio track has its own tone, so the
renders were checked against the source. No real OBS recording has been tested yet.

## Decisions for the builder

| Question | Answer | Decision |
|---|---|---|
| Interpreter | Python 3.12, 3.13 and Resolve's own 3.14 all connect with no environment variables | Use 3.12 from `.venv` and add the Modules folder to `sys.path` in the bridge |
| Embedded audio tracks | A normal append puts tracks 1, 2 and 3 on timeline audio tracks 1, 2 and 3, linked to the video. Missing tracks are created | Append once with no `mediaType`. No WAV extraction or remapping |
| Backup mix | Disabling audio track 1 works. Deleting its items also works and leaves the rest in place | Disable the track, so the backup stays available |
| Several recordings | One call accepts spans from different recordings in order | Append all spans in order |
| Frame units | `startFrame` and `endFrame` use the source frame rate. `recordFrame` includes the timeline start (216000) | Convert in `timebase.py` only |
| Markers | `AddMarker` counts from 0 at the timeline start, unlike `recordFrame` | Subtract the start frame for markers |
| Frame rate | New projects default to 24. The rate can be set before the first clip and is refused afterwards | Set it on the empty timeline, then read it back |
| Render | Quick export works and avoids `AddRenderJob`, which Blackmagic's notes say crashes Resolve | Use quick export for automated checks |

## Measured accuracy

| Timeline (60 fps) | Frames compared | Exact | Off by one | Beep offset |
|---|---|---|---|---|
| Two 60 fps recordings, 4 cuts | 426 | 426 | 0 | 1 to 3 ms, 11 ms at the file start |
| 30 fps source | 680 | 680 | 0 | 1 to 2 ms, 11 ms at the file start |
| 59.94 fps source | 340 | 336 | 4 | 1 to 2 ms |
| Variable frame rate source | 340 | 250 | 90 | 1 to 2 ms |

The variable rate misses are the frames that were removed from the test clip, where Resolve holds the
previous frame. Timing did not drift. The longest test timeline was about 11 seconds, so drift over a
long recording still needs a real file.

Appending 400 cuts took 11.6 s with every position exact, and reading them back took 0.6 s.

## Silent failures the validator must prevent

- A span with zero length cancels the whole call. Nothing is appended and the call returns `None`.
- A missing `endFrame` appends the entire recording.
- A span past the end of the recording is accepted and creates an item longer than its source.
- A reversed span, or a track that does not exist, returns a list holding an empty item. A non-empty
  list is not proof of success, so the builder must read the timeline back.
- A sound effect placed over another one loses its overlapping start. Overlaps need another track.
- A still image ignores its requested length (60 frames requested, 150 placed).
- A marker beyond the end of the timeline is accepted. A second marker on one frame is refused.
- The .mkv files report one frame more than they contain at 60 and 30 fps, because their audio runs
  slightly longer. Clamp to the video stream length from ffprobe.

## Reading a timeline back

- Source in and out points, position, speed, zoom, fades, linked items and clips inside a compound
  clip are all readable.
- For 59.94 fps sources the reported source end was one frame short, so the diff needs a tolerance.
- A clip at 200% speed reports the full source range it covers.
- Fusion keyframes are readable. The API has no call for Edit page keyframes.
- Deleting with ripple moves later markers along with the clips.
- `DuplicateTimeline` switches the current timeline to the copy.
- Importing a file already in the same bin returned the existing clip without a duplicate, which
  differs from the documentation.

## Backup and fallback files

`.drp`, `.edl`, `.otio` and `.fcpxml` all export. The `.fcpxml` export is a folder containing
`Info.fcpxml`. Importing `.drp` and `.edl` files back was not tested.

## Added in milestone 1

- A timeline can use a whole frame rate that differs from its project, such as 60 in a 24 fps project.
  Fractional rates such as 59.94 are refused unless the project itself uses that rate.
- The project frame rate is locked once the project has a timeline. Imported media does not lock it.
- `.otio` import keeps the three embedded audio tracks, track names and the disabled backup track.
  `.fcpxml` import keeps one audio track. The timeline can open at the wrong
  rate: 59.94 became 60 in a 24 fps project, and 60 became 24 in one that already had a timeline.
  Import into a project that uses the rate of the recordings.
- `ExportProject` includes changes that were not saved yet. It fails for a project that was never saved.
- An `.mp4` remuxed from `.mkv` keeps frame times rounded to 1 ms. Resolve then reads 60 fps as 59.94 and
  23.976 as 24. Setting the clip to 60 fps by hand does not repair it: the picture ran 0.6 s ahead of the
  sound after 10 minutes. The probe refuses these files before transcription. Copying them into a new `.mkv`
  with ffmpeg gave exact frames and sync. The other rates OBS offers were read correctly. The remuxes were
  made with ffmpeg, not with OBS.
- When the video of a file starts later than its audio, Resolve counts frames from the start of the file.
- When the audio of an `.mkv` starts 0.5 s later than its video, Resolve places it another 0.5 s too late.
  The same file as `.mp4` is correct. Nothing checks for this yet.
- Resolve crashed twice during test scripts that create and delete scratch projects. The second time it
  left a crash dump (memory access error) right after a new timeline was opened. Repeating those steps 15
  times, with and without a still image, did not crash it, so the cause is unknown.

## Added in milestone 2

- The reported source end is one frame short when the source and timeline rates differ, such as 59.94 in
  a 60 fps timeline. Source start plus duration gives the right frame. In 180 random cuts at 60, 59.94 and
  30 fps it was exact in a 60 fps timeline.
- A 60 fps source in a 59.94 fps timeline really loses its last frame, because the timeline has no room for
  it. Labels are one frame short there.
- The reported source start is always rounded down to a whole frame. Checked at 63 trims and 20 extensions
  each for 59.94, 30 and 23.976 fps in a 60 fps timeline, up to 3 hours into a recording.
- A reversed clip reports its last frame first and an end one below its first frame. A freeze frame
  reports the same start and end.
- A compound clip reports a source range in timeline frames and its content counts from 0. This also
  holds for a compound clip inside another one, a trimmed one and one with changed speed.
- `CreateCompoundClip` with video items only leaves their sound outside the compound clip.
- A Fusion clip has no file path and its content cannot be read.
- Titles and generators have no media pool item. Transitions are listed as items of the same track.
- `GetSourceAudioChannelMapping` gives the channel numbers in the file, which identify mix, mic and game.
- `GetProperties` returns nothing for a timeline that is not the open one.
- Reading 500 cuts with their sound took 6 s.

## Added in milestone 4b

- Resolve imports `.wav`, `.mp3`, `.flac`, `.m4a`, `.aac`, `.aif` and `.aiff`, also with cover art. It refuses `.ogg`,
  `.opus`, `.wma`, `.mka` and `.webm`.
- `startFrame` and `endFrame` of a sound file count at the rate of the project, also in a timeline with another rate.
  `recordFrame` counts at the rate of the timeline.
- A sound placed without a range can be a frame or two longer than its file says.
- A marker note with 800 characters is kept completely.
- `.otio` import places sound files with gaps between them correctly.

## Still open

- Real OBS files: codec (HEVC or AV1), long duration and actual audio layout.
- What `GetProperties()` returns for a clip with Edit page keyframes. This needs a timeline keyframed by hand.
- `SetSourceAudioChannelMapping` changed the stored mapping but not the measured loudness. It is not used.
- Append time above 400 cuts.
