"""Arithmetic on (start, end) ranges in seconds."""

from collections.abc import Iterable

Interval = tuple[float, float]


def merge(ranges: Iterable[Interval], gap: float = 0.0) -> list[Interval]:
    """Sort ranges and join those that overlap or sit within gap of each other. Empty ones are dropped."""
    merged: list[Interval] = []
    for start, end in sorted(ranges):
        if end <= start:
            continue
        if merged and start <= merged[-1][1] + gap:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def overlap(ranges: Iterable[Interval], start: float, end: float) -> float:
    """Seconds of start to end that the ranges cover. They must not overlap each other."""
    return sum(max(min(right, end) - max(left, start), 0.0) for left, right in ranges)


def subtract(ranges: Iterable[Interval], holes: Iterable[Interval]) -> list[Interval]:
    """Return the parts of ranges that no hole covers."""
    left: list[Interval] = []
    merged_holes = merge(holes)
    first = 0
    for start, end in merge(ranges):
        while first < len(merged_holes) and merged_holes[first][1] <= start:
            first += 1
        for hole_start, hole_end in merged_holes[first:]:
            if hole_start >= end:
                break
            if hole_start > start:
                left.append((start, hole_start))
            start = max(start, hole_end)
        if start < end:
            left.append((start, end))
    return left
