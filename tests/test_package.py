from importlib.metadata import version

import evalsentry


def test_installed_version_matches_package_version() -> None:
    assert version("evalsentry") == evalsentry.__version__
