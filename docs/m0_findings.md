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
`Info.fcpxml`. Importing these files back was not tested.

## Still open

- Real OBS files: codec (HEVC or AV1), long duration and actual audio layout.
- What `GetProperties()` returns for a clip with Edit page keyframes. This needs a timeline keyframed by hand.
- `SetSourceAudioChannelMapping` changed the stored mapping but not the measured loudness. It is not used.
- Append time above 400 cuts.
