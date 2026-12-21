"""Development entry points. The installed CLI has no Invoke dependency."""

import sys
from collections.abc import Callable
from functools import partial

from invoke.context import Context
from invoke.exceptions import Exit
from invoke.tasks import Task

from tools import ROOT, selection, staging, typecheck
from tools import install as installer
from tools.organization import pin

task = Task[Callable[..., None]]


def local[R, **P](action: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    try:
        return action(*args, **kwargs)
    except ValueError as error:
        raise Exit(str(error)) from error
    except OSError as error:
        raise Exit("Check file permissions and required local tools.") from error


@task
def build(ctx: Context, org_root: str = "") -> None:
    """Stage the plugin and any verified delivery inputs under .build."""
    verified = local(staging.build, org_root, saved=local(installer.saved))
    if verified:
        print("Staged the developer plugin and CLI with verified delivery dependencies.")


@task
def install(ctx: Context, org_root: str = "", dev: bool = False) -> None:
    """Install or upgrade the plugin and CLI. Use --dev for an isolated home."""
    print(local(installer.install, org_root=org_root, dev=dev))


@task
def uninstall(ctx: Context, dev: bool = False) -> None:
    """Remove only the selected local agentworks installation."""
    print(local(installer.uninstall, dev=dev))


@partial(task, positional=[])
def pin_org(ctx: Context, revision: str = "", org_root: str = "") -> None:
    """Preview a reviewed local revision before replacing the private manifest."""
    if local(pin, revision, org_root, saved=local(installer.saved)):
        print("Saved the reviewed private dependency file.")
    else:
        print("No changes made.")


@task
def clean(ctx: Context) -> None:
    """Remove disposable stages, preserving local settings."""
    local(staging.clean)


@partial(task, positional=[])
def test(ctx: Context, case: str = "") -> None:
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
def lint(ctx: Context, strict: bool = False) -> None:
    """Check first-party Python and tests. Use --strict to require zero typing errors."""
    local(typecheck.check_scope)
    ctx.run("ruff check .")
    ctx.run("ruff format --check .")
    if not local(typecheck.check, ROOT, strict=strict):
        raise Exit("Fix typing errors or reduce the migration baseline.")
