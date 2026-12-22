"""Adapters that invoke the system under test."""

from evalsentry.config.schema import HttpTargetConfig, PythonTargetConfig, TargetConfig
from evalsentry.targets.base import Target
from evalsentry.targets.http import HttpTarget
from evalsentry.targets.python import PythonTarget


def create_target(config: TargetConfig) -> Target:
    match config:
        case PythonTargetConfig():
            return PythonTarget(config)
        case HttpTargetConfig():
            return HttpTarget(config)


__all__ = ["HttpTarget", "PythonTarget", "Target", "create_target"]
