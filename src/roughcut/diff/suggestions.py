"""Point out repeated corrections that could become a rule of the style guide. Only counts, no language model."""

from collections import Counter, defaultdict

from roughcut.schemas.chunk_index import Segment
from roughcut.schemas.diff_report import Change, ScriptResult, SoundChange
from roughcut.schemas.edit_plan import EditPlan

MOST_SUGGESTIONS = 6
REPEATED = 3  # a single correction is no rule yet
MOSTLY = 0.5


def suggest(
    plan: EditPlan, removed: list[Change], restored: list[Change], segments: dict[str, list[Segment]],
    sounds: list[SoundChange], scripts: list[ScriptResult],
) -> list[str]:
    found = []
    cut_for = {edit.id: edit.reason for edit in plan.edits if edit.action == "cut"}
    kept_for = {edit.id: edit.reason for edit in plan.edits if edit.action != "cut"}
    for changes, reasons, what in (
        (restored, cut_for, "brought back {count} parts ({seconds:.0f} s) that were cut as {reason}. Cut less of this?"),
        (removed, kept_for, "cut {count} parts ({seconds:.0f} s) that were kept as {reason}. Keep less of this?"),
    ):
        totals: dict[str, list[float]] = defaultdict(list)
        for change in changes:
            touched = (
                reasons[segment.id] for segment in segments[change.recording]
                if segment.id in reasons and min(segment.end, change.end) - max(segment.start, change.start) > 0
            )
            reason = next(touched, None)
            if reason:
                totals[reason].append(change.end - change.start)
        found += [
            (sum(seconds), f"You {what.format(count=len(seconds), seconds=sum(seconds), reason=reason)}")
            for reason, seconds in totals.items() if len(seconds) >= REPEATED
        ]
    lines = [line for _, line in sorted(found, key=lambda entry: -entry[0])]

    planned = [sound for sound in sounds if sound.change != "added"]
    dropped = sum(sound.change == "removed" for sound in planned)
    if len(planned) >= REPEATED and dropped / len(planned) > MOSTLY:
        lines.append(f"You removed {dropped} of {len(planned)} planned sound effects. Use fewer?")
    for file, count in Counter(sound.file for sound in sounds if sound.change in ("added", "replaced")).most_common(2):
        if count >= REPEATED:
            lines.append(f"You added {file} {count} times yourself. Name it as a favorite?")
    rewritten = [script.rewritten for script in scripts if script.rewritten is not None]
    if len(rewritten) >= REPEATED and sum(rewritten) / len(rewritten) > MOSTLY:
        lines.append(f"You rewrote {sum(rewritten) / len(rewritten):.0%} of the words in the scripts. Add an example of how you would say it?")
    unused = sum(not script.recorded for script in scripts)
    if len(scripts) >= REPEATED and unused / len(scripts) > MOSTLY:
        lines.append(f"You did not record {unused} of {len(scripts)} scripts. Suggest fewer?")
    return lines[:MOST_SUGGESTIONS]
