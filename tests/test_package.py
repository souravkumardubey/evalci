from importlib.metadata import version

import evalci


def test_installed_version_matches_package_version() -> None:
    assert version("evalci") == evalci.__version__
