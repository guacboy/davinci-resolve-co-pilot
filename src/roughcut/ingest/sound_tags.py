"""Suggest tags for sound files with CLAP, a model that compares sounds with words. It runs on this computer."""

import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from itertools import batched
from pathlib import Path

import numpy as np
import torch
from transformers import ClapModel, ClapProcessor
from transformers.utils import logging

from roughcut.errors import RecordingError
from roughcut.media.audio import decode_sound
from roughcut.schemas.sound_library import LibrarySound, SoundLibrary

MODEL = "laion/clap-htsat-unfused"
REVISION = "8fa0f1c6d0433df6e97c127f64b2a1d6c0dcda8a"
SAMPLE_RATE = 48000  # what CLAP expects
PIECE = 10 * SAMPLE_RATE  # it listens to ten seconds at a time
PIECES = {"sfx": 1, "music": 5}  # parts of a long file, evenly spread
BATCH = 16  # files decoded and heard at the same time
LONG_BATCH = 4  # the same for music, which needs more memory

SFX_TAGS = [
    "impact or thud", "boom or explosion", "metal hit", "punch or slap", "gunshot", "glass breaking", "whoosh or swoosh", "pop",
    "click", "beep", "error buzzer", "bell or ding", "gong", "air horn", "alarm or siren", "phone ringing", "cash register",
    "drum roll", "sad trombone", "cartoon boing", "squeaky toy", "fart", "footsteps", "door", "paper", "typing on a keyboard",
    "camera shutter", "writing with a pen", "power tool or engine", "water", "wind", "crickets", "animal", "person laughing",
    "crowd laughing", "crowd cheering", "crowd booing", "crowd gasping", "person screaming", "person talking", "child shouting",
    "person snoring", "person crying", "singing", "dramatic music", "happy music", "sad music", "electronic game sound",
    "magic or teleport sound", "applause", "whistle",
]
MUSIC_TAGS = [
    "chill relaxing", "upbeat happy", "energetic action", "dark tense", "sad emotional", "epic orchestral", "funky jazz",
    "electronic dance", "dreamy ambient", "playful cartoon",
]
SENTENCES = {
    "sfx": {tag: f"this is the sound of {tag}" for tag in SFX_TAGS},
    "music": {tag: f"this is {tag} music" for tag in MUSIC_TAGS},
}
# On the user's 150 sounds, "cartoon boing" was mostly heard in voice clips. It still competes with the other tags.
NEVER_SUGGESTED = {"cartoon boing"}
# Chosen on the same sounds. Below these values, most guesses about voice and meme clips were wrong.
LEAST_SIMILARITY = 0.4
LEAST_SHARE = 0.6
SOURCE = "clap 1"  # raise the number when the tags or limits change, then all files are heard again


class Listener:
    def __init__(self):
        logging.set_verbosity_error()
        logging.disable_progress_bar()
        try:
            self._load(local_files_only=True)
        except OSError:
            print("  downloading the model that listens to sounds, this happens once", flush=True)
            self._load()

    def _load(self, **options) -> None:
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        # Without this, transformers looks online for another file format of the model on every start.
        os.environ["DISABLE_SAFETENSORS_CONVERSION"] = "1"
        os.environ["USE_HUB_KERNELS"] = "0"  # never fetch code from other people
        self.model = ClapModel.from_pretrained(MODEL, revision=REVISION, use_safetensors=False, **options).eval().to(self.device)
        self.processor = ClapProcessor.from_pretrained(MODEL, revision=REVISION, **options)

    @torch.inference_mode()
    def suggest(self, sounds: list[np.ndarray], kind: str) -> list[str | None]:
        """One tag per sound, or None when the model is not sure."""
        tags = list(SENTENCES[kind])
        words = self.processor(text=list(SENTENCES[kind].values()), return_tensors="pt", padding=True).to(self.device)
        known = self.model.get_text_features(**words).pooler_output
        suggestions = []
        for samples in sounds:
            pieces = self.processor(audio=_pieces(samples, PIECES[kind]), sampling_rate=SAMPLE_RATE, return_tensors="pt").to(self.device)
            heard = self.model.get_audio_features(**pieces).pooler_output
            similar = torch.nn.functional.cosine_similarity(heard[:, None], known[None], dim=-1).mean(0)
            share, best = (similar * self.model.logit_scale_a.exp()).softmax(-1).max(-1)
            tag = tags[int(best)]
            is_sure = similar[best] >= LEAST_SIMILARITY and share >= LEAST_SHARE and tag not in NEVER_SUGGESTED
            suggestions.append(tag if is_sure else None)
        return suggestions


def _pieces(samples: np.ndarray, most: int) -> list[np.ndarray]:
    samples = samples.astype(np.float32) / 32768
    count = min(most, max(len(samples) // PIECE, 1))
    latest = max(len(samples) - PIECE, 0)
    starts = np.linspace(0, latest, count).astype(int)
    return [samples[start:start + PIECE] for start in starts]


def add_suggestions(list_path: Path, folder: Path, kind: str, load: Callable[[], Listener]) -> list[str]:
    """Listen to every file that was not heard yet. Returns a line for each file that cannot be decoded."""
    waiting = [sound for sound in SoundLibrary.load(list_path).sounds if sound.suggested_by != SOURCE]
    if not waiting:
        return []
    print(f"listening to {len(waiting)} files", flush=True)
    listener = load()
    heard: dict[tuple, str | None] = {}
    problems = []

    def decode(sound: LibrarySound) -> np.ndarray | None:
        try:
            samples = decode_sound(folder / sound.name, SAMPLE_RATE)
        except RecordingError:
            return None
        return samples if len(samples) else None

    with ThreadPoolExecutor() as pool:
        for batch in batched(waiting, LONG_BATCH if kind == "music" else BATCH):
            decoded = list(zip(batch, pool.map(decode, batch)))
            problems += [f"{sound.name}: cannot be decoded" for sound, samples in decoded if samples is None]
            usable = [(sound, samples) for sound, samples in decoded if samples is not None]
            suggestions = listener.suggest([samples for _, samples in usable], kind)
            heard |= {sound.identity: suggestion for (sound, _), suggestion in zip(usable, suggestions)}

    # Read again, because the user or the director can have changed the list meanwhile.
    library = SoundLibrary.load(list_path)
    library.model_copy(update={"sounds": [
        sound.model_copy(update={"suggestion": heard[sound.identity], "suggested_by": SOURCE}) if sound.identity in heard else sound
        for sound in library.sounds
    ]}).save(list_path)
    return problems
