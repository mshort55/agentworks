"""Development entry points. The installed CLI has no Invoke dependency."""

import sys
import tomllib

from invoke import Exit, task

from tools import ROOT, selection, staging
from tools import install as installer
from tools.imports import IMPORTED_PATHS
from tools.organization import pin


def local(action, *args, **kwargs):
    try:
        return action(*args, **kwargs)
    except ValueError as error:
        raise Exit(str(error)) from error
    except OSError as error:
        raise Exit("Check file permissions and required local tools.") from error


@task
def build(ctx, org_root=""):
    """Stage the plugin and any verified delivery inputs under .build."""
    verified = local(staging.build, org_root, saved=local(installer.saved))
    if verified:
        print("Staged the developer plugin and CLI with verified delivery dependencies.")


@task
def install(ctx, org_root="", dev=False):
    """Install or upgrade the plugin and CLI. Use --dev for an isolated home."""
    print(local(installer.install, org_root=org_root, dev=dev))


@task
def uninstall(ctx, dev=False):
    """Remove only the selected local agentworks installation."""
    print(local(installer.uninstall, dev=dev))


@task(positional=[])
def pin_org(ctx, revision="", org_root=""):
    """Preview a reviewed local revision before replacing the private manifest."""
    if local(pin, revision, org_root, saved=local(installer.saved)):
        print("Saved the reviewed private dependency file.")
    else:
        print("No changes made.")


@task
def clean(ctx):
    """Remove disposable stages, preserving local settings."""
    local(staging.clean)


@task(positional=[])
def test(ctx, case=""):
    """Select a single registered test method with --case."""
    try:
        name = selection.select(sys.argv[1:], case)
    except ValueError as error:
        raise Exit(str(error)) from error
    if name is None:
        print(selection.USAGE)
    elif not selection.run_method(name):
        raise Exit("Test failed or did not complete.")


@task
def lint(ctx):
    """Check all first-party Python, including tests, without executing tests."""
    ruff = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["ruff"]
    if set(ruff.get("extend-exclude", [])) != set(IMPORTED_PATHS):
        raise Exit("Sync Ruff extend-exclude in pyproject.toml with tools.imports.IMPORTED_PATHS.")
    ctx.run("ruff check .")
    ctx.run("ruff format --check .")
