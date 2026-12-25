"""Average the metrics of several videos, and compare one video with a target."""

from roughcut.schemas.style_profile import MetricDistance, Metrics, StyleComparison, TargetProfile

NOT_COMPARED = {"pacing"}  # already covered by the cuts per minute


def average(weighted: list[tuple[Metrics, float]]) -> Metrics:
    """Every video counts by its weight and not by its length. Missing values are left out."""
    def mean(values: list[tuple[float | None, float]]) -> float | None:
        known = [(value, weight) for value, weight in values if value is not None]
        return round(sum(value * weight for value, weight in known) / sum(weight for _, weight in known), 3) if known else None

    combined = {
        name: mean([(getattr(metrics, name), weight) for metrics, weight in weighted])
        for name in Metrics.model_fields if name != "pacing"
    }
    parts = zip(*(metrics.pacing for metrics, _ in weighted))
    weights = [weight for _, weight in weighted]
    return Metrics(**combined, pacing=[mean(list(zip(part, weights))) for part in parts])


def style_distance(video_id: str, own: Metrics, target: TargetProfile) -> StyleComparison:
    """Mean relative difference of all metrics that both sides have."""
    metrics = []
    for name in Metrics.model_fields:
        ours, wanted = getattr(own, name), getattr(target.metrics, name)
        if name in NOT_COMPARED or ours is None or wanted is None:
            continue
        larger = max(ours, wanted)
        distance = abs(ours - wanted) / larger if larger else 0.0
        metrics.append(MetricDistance(name=name, own=ours, target=wanted, distance=round(distance, 3)))
    return StyleComparison(
        video_id=video_id, distance=round(sum(metric.distance for metric in metrics) / len(metrics), 3), metrics=metrics,
    )
