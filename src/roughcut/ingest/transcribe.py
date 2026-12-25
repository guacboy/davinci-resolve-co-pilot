"""Turn the mic track into timed words with faster-whisper."""

import ctypes
from functools import cached_property
from pathlib import Path

import ctranslate2
import numpy as np
from faster_whisper import WhisperModel
from huggingface_hub.errors import LocalEntryNotFoundError

from roughcut.intervals import Interval
from roughcut.media.audio import SAMPLE_RATE
from roughcut.schemas.chunk_index import Word

# faster-whisper needs this CUDA library and does not include it. Resolve does.
CUBLAS = Path("C:/Program Files/Blackmagic Design/DaVinci Resolve/cublas64_12.dll")
LOAD_WITH_ALTERED_SEARCH_PATH = 0x8  # finds the libraries stored next to it

PIECE_SECONDS = 600  # bounds memory on recordings that last hours
# The default of 0.5 skipped clear and quiet lines in tests. 0.2 found them without inventing words.
SPEECH_SENSITIVITY = {"threshold": 0.2}


class Transcriber:
    """Loads the speech model on first use and keeps it for the remaining recordings."""

    def __init__(self, model: str, language: str):
        self.model_name = model
        self.language = language

    @cached_property
    def _model(self) -> WhisperModel:
        device, compute_type = ("cuda", "float16") if _cuda_ready() else ("cpu", "int8")
        print(f"  loading speech model {self.model_name} on {device}", flush=True)
        try:
            return WhisperModel(self.model_name, device=device, compute_type=compute_type, local_files_only=True)
        except LocalEntryNotFoundError:
            print("  downloading the speech model, this happens once", flush=True)
            return WhisperModel(self.model_name, device=device, compute_type=compute_type)

    def words(self, samples: np.ndarray, silences: list[Interval]) -> list[Word]:
        words = []
        for start, end in split_points(len(samples) / SAMPLE_RATE, silences):
            piece = np.asarray(samples[round(start * SAMPLE_RATE):round(end * SAMPLE_RATE)], dtype=np.float32) / 32768
            try:
                heard = self._transcribe(piece)
            except IndexError:  # faster-whisper 1.2.1 can fail this way on audio without speech
                print(f"  warning: no words recognized from {start:.0f} s to {end:.0f} s, check quiet speech there", flush=True)
                continue
            words += [
                Word(start=round(start + float(word.start), 3), end=round(start + float(word.end), 3), text=word.word.strip())
                for word in heard
            ]
        return words

    def _transcribe(self, piece: np.ndarray) -> list:
        segments, _ = self._model.transcribe(
            piece, language=self.language, word_timestamps=True, condition_on_previous_text=False,
            vad_filter=True, vad_parameters=SPEECH_SENSITIVITY,
        )
        return [word for segment in segments for word in segment.words]


def split_points(duration: float, silences: list[Interval]) -> list[Interval]:
    """Cover the recording with pieces of about ten minutes that end inside a silence when one is near."""
    pieces = []
    start = 0.0
    middles = [(silence_start + silence_end) / 2 for silence_start, silence_end in silences]
    while duration - start > PIECE_SECONDS:
        latest = start + PIECE_SECONDS
        end = max((middle for middle in middles if start + PIECE_SECONDS / 2 < middle <= latest), default=latest)
        pieces.append((start, end))
        start = end
    if duration > start:
        pieces.append((start, duration))
    return pieces


def _cuda_ready() -> bool:
    if not ctranslate2.get_cuda_device_count():
        return False
    try:
        ctypes.WinDLL(str(CUBLAS), winmode=LOAD_WITH_ALTERED_SEARCH_PATH)
    except OSError:
        print(f"  {CUBLAS} not found, so speech runs on the processor", flush=True)
        return False
    return True
