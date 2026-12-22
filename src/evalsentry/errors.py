"""Exception hierarchy for evalsentry."""


class EvalsentryError(Exception):
    """Base class for all errors raised by evalsentry."""


class ConfigError(EvalsentryError):
    """An eval suite file is missing, malformed or fails validation."""


class TargetError(EvalsentryError):
    """The system under test could not be invoked or returned an unusable response."""


class StorageError(EvalsentryError):
    """The results database cannot be used (e.g. it was written by a newer version)."""


class ModelError(EvalsentryError):
    """A language model call failed or returned an unusable response."""
