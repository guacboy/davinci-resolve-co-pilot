"""Find the footage under something else on the finished timeline."""

from collections.abc import Iterable

from roughcut.schemas.final_cut import Clip

NEAR_CUT_SECONDS = 1.0  # a moment this close to kept footage is measured from its edge


def sound_clips(clips: Iterable[Clip], kind: str) -> list[Clip]:
    """The sounds of one kind in timeline order. A file with several audio tracks is one clip on each of them."""
    found = {(clip.file, clip.start, clip.end, clip.source_start): clip for clip in clips if clip.kind == kind and clip.media == "audio"}
    return sorted(found.values(), key=lambda clip: clip.start)


def distance(clips: Iterable[Clip], recording: str, at: float, moment: float) -> float | None:
    """Seconds from a planned source moment to a moment of the finished timeline, negative when that is earlier.

    Counted on the timeline, because footage on both sides of a cut can be minutes apart. None when the footage is gone.
    """
    found = []
    for clip in clips:
        if clip.media != "video" or not clip.source or clip.source.recording != recording:
            continue
        inside = min(max(at, clip.source.start), clip.source.end)
        if abs(at - inside) > NEAR_CUT_SECONDS or not clip.speed:
            continue
        passed = inside - clip.source.start if clip.speed > 0 else clip.source.end - inside
        away = moment - (clip.start + passed * 100 / abs(clip.speed))
        found.append((abs(at - inside), abs(away), away))
    return min(found)[2] if found else None


def footage_at(clips: list[Clip], moment: float) -> tuple[str | None, float | None]:
    """Recording and source seconds of the footage on the highest video track. None for both without footage."""
    shown = [clip for clip in clips if clip.source and clip.media == "video" and clip.start <= moment + 1e-6 < clip.end]
    if not shown:
        return None, None
    clip = max(shown, key=lambda found: found.track)
    passed = (moment - clip.start) * abs(clip.speed) / 100
    at = clip.source.start + passed if clip.speed >= 0 else clip.source.end - passed
    return clip.source.recording, round(at, 3)
