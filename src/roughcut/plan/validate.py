"""Check a plan against its recordings before anything reaches Resolve.

Resolve accepts many bad spans without an error (see docs/m0_findings.md), so they must stop here.
"""

from roughcut.plan.spans import keep_span, marker_span, plan_spans
from roughcut.schemas.edit_plan import EditPlan
from roughcut.schemas.recording import Recording


def validate_plan(plan: EditPlan, recordings: list[Recording]) -> list[str]:
    """Return one short problem per bad entry. An empty list means the plan can be built."""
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
    return problems
