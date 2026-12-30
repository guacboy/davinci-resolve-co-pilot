"""Errors that end a command with a message instead of a traceback."""


class RoughcutError(Exception):
    """Base for every problem the user can fix."""


class ConfigError(RoughcutError):
    """A settings file is missing, malformed or contradictory."""


class OpenQuestion(ConfigError):
    """A setting is missing that only the user can confirm. Nothing went wrong."""


class RecordingError(RoughcutError):
    """The recordings of a video cannot be used."""


class PlanError(RoughcutError):
    """An edit plan or chunk index is missing or invalid."""


class LibraryError(RoughcutError):
    """The sound effects or music folder cannot be listed."""


class StyleGuideError(RoughcutError):
    """The style guide snapshot is missing or was not accepted."""


class LocalModelError(RoughcutError):
    """The language model on this computer cannot be used."""


class TrainingError(RoughcutError):
    """There is nothing to train on or to compare."""


class ResolveUnavailable(RoughcutError):
    """Resolve is not running or refuses scripting."""


class DiffError(RoughcutError):
    """The finished timeline cannot be turned into labels."""


class ProfileError(RoughcutError):
    """A finished video cannot be measured."""


class BuildError(RoughcutError):
    """Resolve did not build the timeline as planned."""
