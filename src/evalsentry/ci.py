"""Detect the commit and branch a run belongs to, locally and in CI."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass

GitRunner = Callable[..., str | None]


@dataclass(frozen=True, slots=True)
class Revision:
    sha: str | None
    branch: str | None


def git(*args: str) -> str | None:
    """Run a git command; None when git is missing, fails or prints nothing."""
    try:
        completed = subprocess.run(
            ["git", *args], capture_output=True, text=True, check=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout.strip() or None


def detect_revision(env: Mapping[str, str] | None = None, run_git: GitRunner = git) -> Revision:
    """Best-effort commit sha and branch for the current checkout.

    CI systems often check out a detached commit (GitHub Actions does for pull
    requests), so local git alone would record runs without a branch. The CI
    environment is consulted first for the branch; the sha comes from git,
    matching what `evalsentry compare HEAD` resolves later.
    """
    env = os.environ if env is None else env
    sha = run_git("rev-parse", "HEAD") or env.get("GITHUB_SHA") or None
    return Revision(sha=sha, branch=_ci_branch(env) or _git_branch(run_git))


def _ci_branch(env: Mapping[str, str]) -> str | None:
    if env.get("GITHUB_ACTIONS") == "true":
        # GITHUB_HEAD_REF is the PR's source branch; set only for pull_request events.
        if head_ref := env.get("GITHUB_HEAD_REF"):
            return head_ref
        if env.get("GITHUB_REF_TYPE") == "branch":
            return env.get("GITHUB_REF_NAME") or None
    return None


def _git_branch(run_git: GitRunner) -> str | None:
    branch = run_git("rev-parse", "--abbrev-ref", "HEAD")
    return None if branch == "HEAD" else branch
