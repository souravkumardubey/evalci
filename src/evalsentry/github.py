"""Post evalsentry reports to GitHub pull requests."""

from __future__ import annotations

import json
import os
import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import httpx

from evalsentry.errors import EvalsentryError

DEFAULT_API_URL = "https://api.github.com"
# GitHub rejects comment bodies longer than 65,536 characters.
MAX_COMMENT_CHARS = 65_536
_TRUNCATION_NOTE = "\n\n_…report truncated; see the HTML report artifact for details._\n"
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
_MAX_BACKOFF_S = 30.0


class GitHubError(EvalsentryError):
    """A GitHub API call failed or the pull request context is missing."""


class CommentAction(StrEnum):
    CREATED = "created"
    UPDATED = "updated"


@dataclass(frozen=True, slots=True)
class PullRequestContext:
    repository: str  # "owner/name"
    number: int
    api_url: str = DEFAULT_API_URL

    @classmethod
    def from_actions_env(cls, env: Mapping[str, str] | None = None) -> PullRequestContext:
        """Read the pull request from the GitHub Actions environment and event payload."""
        env = os.environ if env is None else env
        repository, event_path = env.get("GITHUB_REPOSITORY"), env.get("GITHUB_EVENT_PATH")
        if not repository or not event_path:
            raise GitHubError("not running in GitHub Actions (GITHUB_REPOSITORY is not set)")
        try:
            event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise GitHubError(f"cannot read GitHub event payload {event_path}: {exc}") from exc
        number = (event.get("pull_request") or {}).get("number")
        if not isinstance(number, int):
            raise GitHubError("this workflow run is not for a pull request")
        return cls(repository, number, env.get("GITHUB_API_URL") or DEFAULT_API_URL)


def comment_marker(key: str = "comparison") -> str:
    """Hidden HTML comment identifying evalsentry's comment, so it is updated, not duplicated.

    Use distinct keys when several evalsentry jobs comment on the same pull request.
    """
    return f"<!-- evalsentry:{key} -->"


class GitHubClient:
    def __init__(
        self,
        token: str,
        *,
        api_url: str = DEFAULT_API_URL,
        max_retries: int = 3,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._max_retries = max_retries
        self._sleep = sleep
        self._client = httpx.Client(
            base_url=api_url.rstrip("/"),
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "evalsentry",
            },
            timeout=30.0,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def upsert_pr_comment(
        self, pr: PullRequestContext, body: str, *, marker: str = comment_marker()
    ) -> tuple[CommentAction, str]:
        """Update the pull request comment starting with ``marker``, or create one.

        Returns what was done and the comment's URL.
        """
        full_body = _fit(f"{marker}\n{body}")
        existing = self._find_comment(pr, marker)
        if existing is None:
            created = self._request(
                "POST", f"/repos/{pr.repository}/issues/{pr.number}/comments", full_body
            )
            return CommentAction.CREATED, str(created["html_url"])
        updated = self._request(
            "PATCH", f"/repos/{pr.repository}/issues/comments/{existing}", full_body
        )
        return CommentAction.UPDATED, str(updated["html_url"])

    def _find_comment(self, pr: PullRequestContext, marker: str) -> int | None:
        url: str | None = f"/repos/{pr.repository}/issues/{pr.number}/comments?per_page=100"
        while url is not None:
            response = self._send("GET", url)
            for comment in response.json():
                # startswith, so a reply quoting our comment ("> <!-- ...") never matches.
                if str(comment.get("body") or "").startswith(marker):
                    return int(comment["id"])
            url = response.links.get("next", {}).get("url")
        return None

    def _request(self, method: str, url: str, body: str) -> dict[str, Any]:
        data: dict[str, Any] = self._send(method, url, json={"body": body}).json()
        return data

    def _send(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Send a request, retrying rate limits, server errors and connection failures."""
        for attempt in range(self._max_retries + 1):
            is_last = attempt == self._max_retries
            try:
                response = self._client.request(method, url, **kwargs)
            except httpx.TransportError as exc:
                if is_last:
                    raise GitHubError(f"GitHub API request failed: {exc}") from exc
                self._sleep(_backoff(attempt))
                continue
            if response.status_code in RETRYABLE_STATUS and not is_last:
                self._sleep(_retry_after(response) or _backoff(attempt))
                continue
            return self._check(method, url, response)
        raise AssertionError("unreachable: the last attempt always returns or raises")

    def _check(self, method: str, url: str, response: httpx.Response) -> httpx.Response:
        if response.status_code in (401, 403, 404):
            raise GitHubError(
                f"GitHub API returned HTTP {response.status_code} for {method} {url}; "
                "the token may lack `pull-requests: write` permission, or this is a pull "
                "request from a fork, which gets a read-only token"
            )
        if response.is_error:
            raise GitHubError(
                f"GitHub API returned HTTP {response.status_code}: {response.text[:200]}"
            )
        return response


def _backoff(attempt: int) -> float:
    return random.uniform(0, min(_MAX_BACKOFF_S, 1.0 * 2**attempt))


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return min(float(response.headers["retry-after"]), _MAX_BACKOFF_S)
    except (KeyError, ValueError):
        return None


def _fit(body: str) -> str:
    if len(body) <= MAX_COMMENT_CHARS:
        return body
    return body[: MAX_COMMENT_CHARS - len(_TRUNCATION_NOTE)] + _TRUNCATION_NOTE
