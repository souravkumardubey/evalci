"""Exception hierarchy for evalci."""


class EvalciError(Exception):
    """Base class for all errors raised by evalci."""


class ConfigError(EvalciError):
    """An eval suite file is missing, malformed or fails validation."""


class TargetError(EvalciError):
    """The system under test could not be invoked or returned an unusable response."""


class StorageError(EvalciError):
    """The results database cannot be used (e.g. it was written by a newer version)."""


class ModelError(EvalciError):
    """A language model call failed or returned an unusable response."""
