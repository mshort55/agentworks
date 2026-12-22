"""Restrict default discovery and measure ordinary pytest runs."""

import pytest

pytest_plugins = ["tools.pytest_monitor"]


def pytest_configure(config: pytest.Config) -> None:
    # pytest otherwise falls back to the invocation directory below the root
    # or when no configured testpaths exist.
    if config.args_source != pytest.Config.ArgsSource.ARGS:
        roots = [config.rootpath / name for name in config.getini("testpaths")]
        if not roots or any(
            not root.is_dir()
            or root.resolve() != root
            or any(path.is_symlink() for path in root.rglob("*"))
            for root in roots
        ):
            raise pytest.UsageError("Expected reviewed directories from testpaths")
        config.args = [str(root) for root in roots]
