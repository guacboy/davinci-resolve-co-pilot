"""Check a plan against its recordings before anything reaches Resolve.

Resolve accepts many bad spans without an error (see docs/m0_findings.md), so they must stop here.
"""

from collections.abc import Collection

from roughcut.plan.patch import missing_file
from roughcut.plan.spans import keep_span, marker_span, plan_spans
from roughcut.schemas.edit_plan import EditPlan
from roughcut.schemas.recording import Recording

SPARE_ROOM = 0.5  # seconds a voiceover may be too long, because its length is an estimate


def validate_plan(plan: EditPlan, recordings: list[Recording], library: Collection[str] = ()) -> list[str]:
    """Return one short problem per bad entry. An empty list means the plan can be built.

    The library holds the names of all sound effects.
    """
    if not plan.keep:
        return ["keep: nothing is kept, so there is no timeline to build"]
    positions = {recording.id: position for position, recording in enumerate(recordings)}
    problems = []
    previous = None  # position and end frame of the last good entry
    for number, keep in enumerate(plan.keep):
        entry = f"keep[{number}]"
        if keep.recording not in positions:
            problems.append(f"{entry}: unknown recording {keep.recording}")
            continue
        position = positions[keep.recording]
        recording = recordings[position]
        span = keep_span(keep, recording)
        if keep.start < 0:
            problems.append(f"{entry}: starts before the recording ({keep.start:g} s)")
        elif span.end_frame > recording.frame_count:
            problems.append(f"{entry}: ends at {keep.end:g} s, but {keep.recording} is {recording.duration:g} s long")
        elif span.end_frame <= span.start_frame:
            problems.append(f"{entry}: is shorter than one frame ({keep.start:g} to {keep.end:g} s)")
        elif previous and position < previous[0]:
            problems.append(f"{entry}: {keep.recording} comes after a later recording")
        elif previous and position == previous[0] and span.start_frame < previous[1]:
            problems.append(f"{entry}: overlaps or comes before an earlier range of {keep.recording}")
        else:
            previous = (position, span.end_frame)
    if not problems:
        spans = plan_spans(plan, recordings)
        problems = [f"{marker.id}: has a {marker.kind} marker, but is cut" for marker in plan.markers if not marker_span(marker, spans)]
        problems += [f"{zoom.id}: the footage of its {zoom.size} zoom is cut" for zoom in plan.zooms if not marker_span(zoom, spans)]
        problems += [f"{item.id}: the footage for {item.file} is cut" for item in plan.music if not marker_span(item, spans)]
        problems += [f"{item.id}: has a subtitle, but its words are cut" for item in plan.subtitles if not marker_span(item, spans)]
        for sound in plan.sfx:
            if sound.file not in library:
                problems.append(f"{sound.id}: {missing_file(sound.file, library)}")
            if not marker_span(sound, spans):
                problems.append(f"{sound.id}: the moment for {sound.file} is cut")
        for item in plan.voiceovers:
            if not marker_span(item, spans):
                problems.append(f"{item.id}: has a voiceover, but is cut")
            elif item.seconds > item.room + SPARE_ROOM:
                problems.append(
                    f"{item.id}: the voiceover takes about {item.seconds:.1f} s, but only {item.room:.1f} s are free. "
                    "Shorten it, or keep more footage without speech there"
                )
    return problems
