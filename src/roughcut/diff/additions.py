"""Compare planned sound effects and scripts with the finished edit."""

from collections.abc import Callable, Sequence
from difflib import SequenceMatcher
from math import inf

from roughcut.diff.moments import distance, footage_at, sound_clips
from roughcut.schemas.diff_report import DiffReport, ScriptResult, SoundChange
from roughcut.schemas.edit_plan import SCRIPT_TO_WRITE, EditPlan, Sfx, Voiceover
from roughcut.schemas.final_cut import Clip, VoiceoverTake

SAME_MOMENT_SECONDS = 0.25
SAME_PLACE_SECONDS = 0.75  # another sound this close took over its job
LONGEST_MOVE_SECONDS = 15.0  # further away, it is a removed and an added one
SAME_SOUND_SECONDS = 0.5  # the separate sounds of one file are further apart than this
SAME_SCRIPT = 0.5  # share of the spoken words that come from the script
MOST_LINES = 8


def compare_sounds(planned: list[Sfx], clips: list[Clip]) -> list[SoundChange]:
    """Compared with where the planned footage is now, so other cuts before a sound do not count as moving it."""
    open_plan, open_used = list(planned), used_sounds(clips)
    changes = []

    def pair(change: str, longest: float, fits: Callable[[Sfx, Clip], bool]) -> None:
        """Closest pairs first."""
        away = {
            (i, j): distance(clips, sound.recording, sound.at, used.start)
            for i, sound in enumerate(open_plan) for j, used in enumerate(open_used) if fits(sound, used)
        }
        near = [places for places, seconds in away.items() if seconds is not None and abs(seconds) <= longest]
        gone, taken = set(), set()
        for i, j in sorted(near, key=lambda places: abs(away[places])):
            if i in gone or j in taken:
                continue
            gone.add(i)
            taken.add(j)
            sound, used = open_plan[i], open_used[j]
            recording, at = footage_at(clips, used.start)
            changes.append(SoundChange(
                change=change, file=_file(used), planned_file=sound.file if change == "replaced" else None,
                recording=recording, at=at, planned_at=sound.at, moved_by=round(away[i, j], 3),
            ))
        open_plan[:] = [sound for i, sound in enumerate(open_plan) if i not in gone]
        open_used[:] = [used for j, used in enumerate(open_used) if j not in taken]

    def is_same_file(sound: Sfx, used: Clip) -> bool:
        return sound.file.casefold() == _file(used).casefold()

    pair("kept", SAME_MOMENT_SECONDS, is_same_file)
    pair("moved", LONGEST_MOVE_SECONDS, is_same_file)
    pair("replaced", SAME_PLACE_SECONDS, lambda sound, used: True)
    changes += [SoundChange(change="removed", file=sound.file, recording=sound.recording, planned_at=sound.at) for sound in open_plan]
    for used in open_used:
        recording, at = footage_at(clips, used.start)
        changes.append(SoundChange(change="added", file=_file(used), recording=recording, at=at))
    return changes


def _file(clip: Clip) -> str:
    return clip.file or clip.name


def used_sounds(clips: list[Clip]) -> list[Clip]:
    """One entry per sound, also when the user split it. Another sound of the same file is further away in it."""
    sounds = sound_clips(clips, "sfx")
    return [
        sound for sound in sounds
        if not any(
            other.file == sound.file and other is not sound and abs(other.end - sound.start) < 0.02
            and other.source_start < sound.source_start < _source_end(other) + SAME_SOUND_SECONDS
            for other in sounds
        )
    ]


def _source_end(clip: Clip) -> float:
    return clip.source_start + (clip.end - clip.start) * abs(clip.speed) / 100


def compare_scripts(plan: EditPlan, takes: list[VoiceoverTake], clips: Sequence[Clip] = ()) -> tuple[list[ScriptResult], int]:
    """How much of each script was rewritten, and how many takes belong to none."""
    scripts = [("intro", plan.intro.text)] if plan.intro else []
    scripts += [(item.id, item.text) for item in plan.voiceovers]
    spoken: dict[str, list[str]] = {name: [] for name, _ in scripts}
    unscripted = 0
    for take in takes:
        said = _plain_words(take.text)
        shares = [(_common(said, _plain_words(text)) / max(len(said), 1), name) for name, text in scripts]
        share, name = max(shares, key=lambda entry: entry[0], default=(0.0, None))
        if share < SAME_SCRIPT:
            # Rewritten completely, but recorded for the same moment.
            open_scripts = [(seconds_away(take, item, clips), item.id) for item in plan.voiceovers if not spoken[item.id]]
            away, name = min(open_scripts, default=(inf, None))
            name = name if away <= LONGEST_MOVE_SECONDS else None
        if name is None:
            unscripted += 1
        else:
            spoken[name] += said
    results = []
    for name, text in scripts:
        wanted, said = _plain_words(text), spoken[name]
        has_script = bool(said) and text != SCRIPT_TO_WRITE
        rewritten = round(1 - 2 * _common(said, wanted) / (len(said) + len(wanted)), 2) if has_script else None
        results.append(ScriptResult(id=name, recorded=bool(said), rewritten=rewritten))
    return results, unscripted


def seconds_away(take: VoiceoverTake, planned: Voiceover, clips: Sequence[Clip]) -> float:
    """On the timeline or in the same footage. On both sides of a cut, the footage can be minutes apart."""
    in_footage = abs(take.at - planned.at) if take.recording == planned.recording else inf
    on_timeline = distance(clips, planned.recording, planned.at, take.start)
    return min(in_footage, inf if on_timeline is None else abs(on_timeline))


def _common(left: list[str], right: list[str]) -> int:
    return sum(block.size for block in SequenceMatcher(None, left, right, autojunk=False).get_matching_blocks())


def _plain_words(text: str) -> list[str]:
    words = ("".join(filter(str.isalnum, word.lower())) for word in text.split())
    return [word for word in words if word]


def report_lines(report: DiffReport) -> list[str]:
    """Sounds, scripts and suggestions in a few lines, for the director and the command line."""
    lines = []
    if report.sound_counts:
        lines.append(f"sound effects: {', '.join(f'{count} {change}' for change, count in report.sound_counts.items())}")
        lines += [f"  {_sound_line(sound)}" for sound in report.sounds[:MOST_LINES]]
    if report.scripts:
        states = (
            f"{script.id} {_script_state(script)}" for script in report.scripts[:MOST_LINES]
        )
        lines.append(f"scripts: {', '.join(states)}")
    if report.unscripted_voiceovers:
        lines.append(f"voiceovers without a script: {report.unscripted_voiceovers}")
    if report.suggestions:
        lines += ["ideas for the style guide, the user decides:", *(f"  {suggestion}" for suggestion in report.suggestions)]
    return lines


def _script_state(script: ScriptResult) -> str:
    if not script.recorded:
        return "not recorded"
    return "recorded" if script.rewritten is None else f"{script.rewritten:.0%} rewritten"


def _sound_line(sound: SoundChange) -> str:
    where = f" in {sound.recording}" if sound.recording else ""
    if sound.change == "moved":
        return f"moved {sound.file} by {sound.moved_by:+.1f} s{where}"
    if sound.change == "replaced":
        return f"replaced {sound.planned_file} with {sound.file}{where}"
    return f"{sound.change} {sound.file}{where}"
