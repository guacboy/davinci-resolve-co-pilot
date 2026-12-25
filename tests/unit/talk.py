"""Made-up speech with exact word times."""

from roughcut.schemas.chunk_index import Word


def say(text: str, start: float, length: float = 0.3, step: float = 0.4) -> list[Word]:
    """Words of equal length that start every step seconds."""
    return [
        Word(start=round(start + number * step, 3), end=round(start + number * step + length, 3), text=word)
        for number, word in enumerate(text.split())
    ]
