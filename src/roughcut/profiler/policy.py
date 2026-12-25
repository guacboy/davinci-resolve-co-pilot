"""Turn the target profile and the user's finished videos into aims for the next video."""

from pathlib import Path

from roughcut.profiler.combine import average
from roughcut.schemas.style_policy import StylePolicy
from roughcut.schemas.style_profile import Metrics, TargetProfile, VideoProfile

STEP = 0.25  # share of the way to the target in one video, so the style changes gradually
NEWEST_VIDEOS = 5  # older ones no longer show the user's current habits


def make_policy(target: Metrics, own: list[Metrics]) -> StylePolicy:
    """Without finished videos there are no habits to start from, so the target itself is the aim."""
    if not own:
        return StylePolicy(current=None, current_videos=0, target=target, aim=target)
    current = average([(metrics, 1.0) for metrics in own])
    aim = average([(current, 1 - STEP), (target, STEP)])
    # A value that is missing on one side cannot move. The average would take it over from the other side.
    kept = {name: getattr(target, name) for name in Metrics.model_fields if getattr(current, name) is None}
    return StylePolicy(current=current, current_videos=len(own), target=target, aim=aim.model_copy(update=kept))


def update_policy(workspace: Path, target: TargetProfile) -> Path:
    profiles = sorted(workspace.glob("*/finished_profile.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    own = [VideoProfile.load(path).metrics for path in profiles[:NEWEST_VIDEOS]]
    path = policy_path(workspace)
    make_policy(target.metrics, own).save(path)
    return path


def policy_path(workspace: Path) -> Path:
    return workspace / "references" / "style_policy.json"


def target_path(workspace: Path) -> Path:
    return workspace / "references" / "target_profile.json"
