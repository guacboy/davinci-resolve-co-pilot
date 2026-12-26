"""Made-up finished edits."""

from roughcut.schemas.final_cut import Clip, FinalCut, Range, VoiceoverTake


def finish(desk, *shown: tuple, sounds=(), takes=(), speed: float = 100.0) -> FinalCut:
    """Save the labels of an edit that shows these source ranges one after the other.

    shown: start and end, and the recording when it is not the first. sounds: file and timeline seconds.
    takes: timeline seconds, recording, source seconds and text.
    """
    ranges = [Range(recording=name[0] if name else "rec01", start=start, end=end) for start, end, *name in shown]
    clips, position = [], 0.0
    for part in ranges:
        length = (part.end - part.start) * 100 / speed
        clips.append(Clip(
            kind="recording", media="video", track=1, name=part.recording, start=position, end=position + length, source=part, speed=speed,
        ))
        position += length
    for file, start, *source_start in sounds:
        clips.append(Clip(
            kind="sfx", media="audio", track=4, name=file, file=file, start=start, end=start + 0.5, source_start=source_start[0] if source_start else 0.0,
        ))
    kept: list[Range] = []
    for part in sorted(ranges, key=lambda item: (item.recording, item.start)):
        if part not in kept:
            kept.append(part)
    final = FinalCut(
        video_id=desk.name, timeline="t", recordings=[item.recording for item in desk.video.load_index().recordings],
        kept=kept, shown=ranges, repeated=[], mic_only=[], clips=clips,
        voiceovers=[VoiceoverTake(file="v.wav", start=start, end=start + 1, recording=name, at=at, text=text) for start, name, at, text in takes],
    )
    final.save(desk.workspace / "final_cut.json")
    return final
