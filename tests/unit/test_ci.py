import pytest

from evalsentry.ci import GitRunner, Revision, detect_revision


def _git(sha: str | None = "abc123", branch: str | None = "HEAD") -> GitRunner:
    def run_git(*args: str) -> str | None:
        return branch if "--abbrev-ref" in args else sha

    return run_git


@pytest.mark.parametrize(
    ("env", "expected_branch"),
    [
        # pull_request: detached merge commit, branch comes from GITHUB_HEAD_REF
        (
            {"GITHUB_ACTIONS": "true", "GITHUB_HEAD_REF": "feat", "GITHUB_REF_NAME": "7/merge"},
            "feat",
        ),
        # push to a branch
        (
            {"GITHUB_ACTIONS": "true", "GITHUB_REF_TYPE": "branch", "GITHUB_REF_NAME": "main"},
            "main",
        ),
        # tag push: no branch
        ({"GITHUB_ACTIONS": "true", "GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "v1"}, None),
        # outside GitHub, these variables are ignored
        ({"GITHUB_HEAD_REF": "feat"}, None),
    ],
)
def test_branch_from_github_actions_environment(
    env: dict[str, str], expected_branch: str | None
) -> None:
    assert detect_revision(env, _git(branch="HEAD")) == Revision("abc123", expected_branch)


def test_local_checkout_uses_git() -> None:
    assert detect_revision({}, _git(branch="my-branch")) == Revision("abc123", "my-branch")


def test_sha_falls_back_to_github_sha_without_git() -> None:
    revision = detect_revision({"GITHUB_SHA": "fff"}, _git(sha=None, branch=None))

    assert revision == Revision("fff", None)
