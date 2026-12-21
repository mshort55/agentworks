"""Development entry points. The installed CLI has no Invoke dependency."""

import sys

from invoke import Exit, task

from tools import build as outputs
from tools import install as installer
from tools import selection, staging
from tools.fleet import pin


def local(action, *args, **kwargs):
    try:
        return action(*args, **kwargs)
    except ValueError as error:
        raise Exit(str(error)) from error
    except OSError as error:
        raise Exit("Check file permissions and required local tools.") from error


@task
def package(ctx):
    """Write the allowlisted public source archive from HEAD."""
    print(local(outputs.package))


@task
def build(ctx, fleet_root=""):
    """Stage the plugin and any verified delivery inputs under .build."""
    verified = local(staging.build, fleet_root, saved=local(installer.saved))
    if verified:
        print("Staged the developer plugin and CLI with verified delivery dependencies.")


@task
def install(ctx, fleet_root="", dev=False):
    """Install or upgrade the plugin and CLI. Use --dev for an isolated home."""
    print(local(installer.install, fleet_root=fleet_root, dev=dev))


@task
def uninstall(ctx, dev=False):
    """Remove only the selected local agentworks installation."""
    print(local(installer.uninstall, dev=dev))


@task(positional=[])
def pin_fleet(ctx, revision="", fleet_root=""):
    """Preview a reviewed local revision before replacing the private manifest."""
    if local(pin, revision, fleet_root, saved=local(installer.saved)):
        print("Saved the reviewed private dependency file.")
    else:
        print("No changes made.")


@task
def clean(ctx):
    """Remove disposable stages and the source archive, preserving local settings."""
    local(staging.clean)
    local(outputs.clean)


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
    """Check development code without executing tests."""
    ctx.run("ruff check tasks.py tools tests")
    ctx.run("ruff format --check tasks.py tools tests")
