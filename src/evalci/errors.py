"""Exception hierarchy for evalci."""


class EvalciError(Exception):
    """Base class for all errors raised by evalci."""


class ConfigError(EvalciError):
    """An eval suite file is missing, malformed or fails validation."""
