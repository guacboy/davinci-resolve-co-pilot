"""Read what is said in the voiceovers of the finished edit."""

from pathlib import Path

from roughcut.diff.moments import footage_at, sound_clips
from roughcut.errors import DiffError
from roughcut.ingest.index import cached_words
from roughcut.ingest.transcribe import Transcriber
from roughcut.media.audio import decode_sound
from roughcut.schemas.chunk_index import Word
from roughcut.schemas.final_cut import Clip, VoiceoverTake

SAME_TAKE_SECONDS = 1.5  # a shorter gap between two pieces of one file is a cut inside the take


def find_takes(clips: list[Clip], folder: Path, cache: Path, transcriber: Transcriber) -> list[VoiceoverTake]:
    """One take for each stretch of a voiceover file, with the words in the parts that were used."""
    takes: list[list[Clip]] = []
    pieces = sound_clips(clips, "voiceover")
    for clip in pieces:
        for take in takes:
            if take[-1].file == clip.file and 0 <= clip.start - take[-1].end + 1e-6 <= SAME_TAKE_SECONDS:
                take.append(clip)
                break
        else:
            takes.append([clip])
    words = {name: _words(folder / name, cache / f"{name}.json", transcriber) for name in {clip.file for clip in pieces}}
    found = []
    for take in takes:
        recording, at = footage_at(clips, take[0].start)
        text = " ".join(word.text for clip in take for word in words[clip.file] if _is_heard(word, clip))
        found.append(VoiceoverTake(file=take[0].file, start=take[0].start, end=take[-1].end, recording=recording, at=at, text=text))
    return found


def _words(path: Path, cache: Path, transcriber: Transcriber) -> list[Word]:
    if not path.is_file():
        raise DiffError(f"the voiceover {path} is in the timeline, but the file is gone")
    file = path.stat()
    return cached_words((file.st_size, file.st_mtime_ns), lambda: transcriber.words(decode_sound(path), []), transcriber, cache)


def _is_heard(word: Word, clip: Clip) -> bool:
    length = (clip.end - clip.start) * abs(clip.speed) / 100
    return clip.source_start <= (word.start + word.end) / 2 < clip.source_start + length
