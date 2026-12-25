"""Decode the sound of a finished video and split it into voice and everything else."""

import subprocess
from functools import cached_property
from pathlib import Path

import numpy as np

from roughcut.errors import ProfileError
from roughcut.media.audio import SAMPLE_RATE

STEREO_RATE = 44100  # what Demucs expects
MODEL = "htdemucs"
PIECE_SECONDS = 300  # bounds memory on long videos
CONTEXT_SECONDS = 5  # heard around each piece, so its edges sound like the rest
SILENT_PEAK = 32768 * 10 ** (-70 / 20)


def read_sound(path: Path, folder: Path) -> np.ndarray | None:
    """The first audio track as 16-bit stereo samples, kept in the folder. None when nothing can be heard."""
    output = folder / "sound.pcm"
    # The filter fills gaps and a late start with silence, which keeps sample positions equal to video time.
    command = [
        "ffmpeg", "-v", "error", "-y", "-i", str(path), "-map", "0:a:0", "-af", "aresample=async=1:first_pts=0",
        "-ac", "2", "-ar", str(STEREO_RATE), "-f", "s16le", str(output),
    ]
    result = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise ProfileError(f"{path.name}: audio cannot be decoded\n{result.stderr.strip()}")
    samples = np.fromfile(output, dtype=np.int16).reshape(-1, 2)
    return samples if len(samples) and np.max(np.abs(samples.astype(np.int32))) > SILENT_PEAK else None


class Separator:
    """Loads Demucs on first use and keeps it for the remaining videos."""

    @cached_property
    def _model(self):
        from demucs.pretrained import get_model  # slow to import and only needed here
        print(f"  loading {MODEL} to separate voices, the first run downloads it", flush=True)
        return get_model(MODEL).eval()

    def split(self, sound: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Voice and everything else, as 16-bit mono samples at the rate Whisper expects."""
        import torch
        from demucs.apply import apply_model
        from julius import resample_frac

        device = "cuda" if torch.cuda.is_available() else "cpu"
        voice_index = self._model.sources.index("vocals")
        context = CONTEXT_SECONDS * STEREO_RATE
        voices, others = [], []
        for start in range(0, len(sound), PIECE_SECONDS * STEREO_RATE):
            end = min(start + PIECE_SECONDS * STEREO_RATE, len(sound))
            first = max(start - context, 0)
            piece = torch.from_numpy(sound[first:end + context].astype(np.float32).T / 32768)
            level = max(float(piece.std()), 1e-4)  # the model expects sound at a normal level
            with torch.inference_mode():
                sources = apply_model(self._model, piece[None] / level, device=device, shifts=0, overlap=0.1)[0]
            voice = sources[voice_index].cpu() * level
            for part, found in ((voices, voice), (others, piece - voice)):
                part.append(found.mean(0)[start - first:end - first])
        torch.cuda.empty_cache()  # leaves room for the speech model
        return tuple(
            (resample_frac(torch.cat(part), STEREO_RATE, SAMPLE_RATE).clamp(-1, 1) * 32767).short().numpy()
            for part in (voices, others)
        )
