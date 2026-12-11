"""Adapters that invoke the system under test."""

from evalci.config.schema import HttpTargetConfig, PythonTargetConfig, TargetConfig
from evalci.targets.base import Target
from evalci.targets.http import HttpTarget
from evalci.targets.python import PythonTarget


def create_target(config: TargetConfig) -> Target:
    match config:
        case PythonTargetConfig():
            return PythonTarget(config)
        case HttpTargetConfig():
            return HttpTarget(config)


__all__ = ["HttpTarget", "PythonTarget", "Target", "create_target"]
