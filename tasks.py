"""Development entry points. The installed CLI has no Invoke dependency."""

import sys

from invoke import Exit, task

from tools import build as outputs
from tools import selection


@task
def package(ctx):
    """Write the allowlisted public source archive from HEAD."""
    print(outputs.package())


@task
def build(ctx, fleet_root=""):
    """Build the public source archive. Dependency assembly is pending."""
    if fleet_root:
        raise Exit("Private dependency assembly is unavailable in this checkout.")
    package(ctx)


@task
def install(ctx, fleet_root="", dev=False):
    """Reserved for installation and upgrades."""
    raise Exit("The plugin and CLI installer is pending. No changes made.")


@task
def uninstall(ctx, dev=False):
    """Reserved for removal of managed installations."""
    raise Exit("The managed installer is pending. No changes made.")


@task
def pin_fleet(ctx, revision="", fleet_root=""):
    """Reserved for previewing and confirming a local dependency revision."""
    raise Exit("Dependency pinning is pending. No changes made.")


@task
def clean(ctx):
    """Remove generated public output."""
    outputs.clean()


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
