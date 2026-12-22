import json
from pathlib import Path

import httpx
import pytest

from evalsentry.github import (
    MAX_COMMENT_CHARS,
    CommentAction,
    GitHubClient,
    GitHubError,
    PullRequestContext,
    comment_marker,
)

PR = PullRequestContext("octo/app", 7, "https://api.github.local")
MARKER = comment_marker()


class FakeGitHub:
    """In-memory issue comments API with two-page pagination."""

    def __init__(self, comments: list[dict[str, object]] | None = None) -> None:
        self.comments = comments or []
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.method == "GET":
            page = int(request.url.params.get("page", "1"))
            items = self.comments[:2] if page == 1 else self.comments[2:]
            headers = {}
            if page == 1 and len(self.comments) > 2:
                headers["link"] = f'<{request.url.copy_merge_params({"page": "2"})}>; rel="next"'
            return httpx.Response(200, json=items, headers=headers)
        body = json.loads(request.content)["body"]
        if request.method == "POST" and path == "/repos/octo/app/issues/7/comments":
            comment = {"id": 100 + len(self.comments), "body": body}
            self.comments.append(comment)
            return httpx.Response(201, json={**comment, "html_url": "https://gh/c/new"})
        if request.method == "PATCH" and path.startswith("/repos/octo/app/issues/comments/"):
            comment_id = int(path.rsplit("/", 1)[1])
            for comment in self.comments:
                if comment["id"] == comment_id:
                    comment["body"] = body
            return httpx.Response(
                200, json={"id": comment_id, "html_url": f"https://gh/c/{comment_id}"}
            )
        return httpx.Response(404)

    def client(self) -> GitHubClient:
        return GitHubClient("tok", api_url=PR.api_url, transport=httpx.MockTransport(self.handler))


def test_creates_comment_with_marker_and_auth_headers() -> None:
    github = FakeGitHub()

    action, url = github.client().upsert_pr_comment(PR, "report")

    assert (action, url) == (CommentAction.CREATED, "https://gh/c/new")
    assert github.comments[0]["body"] == f"{MARKER}\nreport"
    assert github.requests[0].headers["Authorization"] == "Bearer tok"


def test_updates_existing_comment_found_on_a_later_page() -> None:
    github = FakeGitHub(
        [
            {"id": 1, "body": "LGTM"},
            {"id": 2, "body": f"> {MARKER}\nquoted by a reviewer"},
            {"id": 3, "body": f"{MARKER}\nold report"},
        ]
    )

    action, url = github.client().upsert_pr_comment(PR, "new report")

    assert (action, url) == (CommentAction.UPDATED, "https://gh/c/3")
    assert github.comments[2]["body"] == f"{MARKER}\nnew report"
    assert github.comments[1]["body"] == f"> {MARKER}\nquoted by a reviewer"
    assert len(github.comments) == 3


def test_different_marker_keys_keep_separate_comments() -> None:
    github = FakeGitHub([{"id": 1, "body": f"{MARKER}\nsuite A"}])

    action, _ = github.client().upsert_pr_comment(PR, "suite B", marker=comment_marker("b"))

    assert action is CommentAction.CREATED
    assert len(github.comments) == 2


def test_oversized_report_is_truncated_to_github_limit() -> None:
    github = FakeGitHub()

    github.client().upsert_pr_comment(PR, "x" * (MAX_COMMENT_CHARS + 10))

    body = str(github.comments[0]["body"])
    assert len(body) == MAX_COMMENT_CHARS
    assert body.endswith("see the HTML report artifact for details._\n")


def test_forbidden_explains_permissions_and_forks() -> None:
    client = GitHubClient(
        "tok",
        transport=httpx.MockTransport(lambda _: httpx.Response(403, text="no")),
        sleep=lambda _: None,
    )

    with pytest.raises(GitHubError, match=r"pull-requests: write.*fork"):
        client.upsert_pr_comment(PR, "report")


def test_context_is_read_from_actions_environment(tmp_path: Path) -> None:
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"number": 42}}))
    env = {
        "GITHUB_REPOSITORY": "octo/app",
        "GITHUB_EVENT_PATH": str(event),
        "GITHUB_API_URL": "https://ghe.local/api/v3",
    }

    assert PullRequestContext.from_actions_env(env) == PullRequestContext(
        "octo/app", 42, "https://ghe.local/api/v3"
    )


@pytest.mark.parametrize(
    ("event", "error"),
    [({"ref": "refs/heads/main"}, "not for a pull request"), (None, "not running in GitHub")],
)
def test_context_errors(tmp_path: Path, event: dict[str, str] | None, error: str) -> None:
    env: dict[str, str] = {}
    if event is not None:
        path = tmp_path / "event.json"
        path.write_text(json.dumps(event))
        env = {"GITHUB_REPOSITORY": "octo/app", "GITHUB_EVENT_PATH": str(path)}

    with pytest.raises(GitHubError, match=error):
        PullRequestContext.from_actions_env(env)


def test_transient_failures_are_retried_honouring_retry_after() -> None:
    github = FakeGitHub()
    failures = [httpx.Response(503, text="busy"), httpx.Response(429, headers={"retry-after": "4"})]
    sleeps: list[float] = []

    def flaky(request: httpx.Request) -> httpx.Response:
        return failures.pop(0) if failures else github.handler(request)

    client = GitHubClient("tok", transport=httpx.MockTransport(flaky), sleep=sleeps.append)

    action, _ = client.upsert_pr_comment(PR, "report")

    assert action is CommentAction.CREATED
    assert len(sleeps) == 2
    assert sleeps[1] == 4.0


def test_persistent_server_errors_give_up_after_max_retries() -> None:
    calls: list[httpx.Request] = []

    def down(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(503, text="No server is currently available")

    client = GitHubClient(
        "tok", max_retries=2, transport=httpx.MockTransport(down), sleep=lambda _: None
    )

    with pytest.raises(GitHubError, match="HTTP 503"):
        client.upsert_pr_comment(PR, "report")
    assert len(calls) == 3
