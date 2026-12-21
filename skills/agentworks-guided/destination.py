"""Check the single Git push destination for both tracks."""

import re
from collections.abc import Callable


def push_url(git: Callable[[str, str, str, str, str], str], remote: str, repository: str) -> str:
    url = git("remote", "get-url", "--push", "--all", remote)
    if not re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
        + re.escape(repository)
        + r"(?:\.git)?",
        url,
    ):
        raise ValueError("Unexpected push destination")
    return url
