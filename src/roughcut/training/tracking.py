"""Record training runs and evaluations with MLflow, in a file on this computer."""

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"  # has to be set before the import, nothing may leave this computer
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")

import mlflow  # noqa: E402

from roughcut.errors import TrainingError  # noqa: E402

DATABASE = "mlflow.db"


@contextmanager
def tracked(folder: Path, experiment: str, name: str, parameters: dict) -> Iterator[None]:
    """Metrics that are logged inside belong to this run. An error marks it as failed."""
    folder.mkdir(parents=True, exist_ok=True)
    database = (folder / DATABASE).absolute()
    try:
        mlflow.set_tracking_uri(f"sqlite:///{database.as_posix()}")
        if mlflow.get_experiment_by_name(experiment) is None:
            mlflow.create_experiment(experiment, artifact_location=(folder / "artifacts").absolute().as_uri())
        mlflow.set_experiment(experiment)
        mlflow.start_run(run_name=name)
        mlflow.log_params(parameters)
    except Exception as error:  # MLflow passes on errors of the database package as they are
        _write(mlflow.end_run, "FAILED")
        raise TrainingError(
            f"the history {database} cannot be used. Close programs that use it, or rename it to start a new one ({_reason(error)})"
        ) from error
    status = "FAILED"
    try:
        yield
        status = "FINISHED"
    finally:
        _write(mlflow.end_run, status)


def log(metrics: dict[str, float | None], step: int | None = None) -> None:
    _write(mlflow.log_metrics, {name: value for name, value in metrics.items() if value is not None}, step=step)


def _write(change: Callable, *values, **options) -> None:
    """A problem with the history must not end a training that takes hours."""
    try:
        change(*values, **options)
    except Exception as error:
        print(f"warning: the history is incomplete ({_reason(error)})", flush=True)


def _reason(error: Exception) -> str:
    """One line. The database package puts a hint for programmers in front of some errors."""
    lines = str(error).strip().splitlines()
    return next((line for line in lines if not line.startswith("(raised as a result")), type(error).__name__)
