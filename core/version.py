"""The version the footer reports.

The production image supplies ``VINKOLL_VERSION`` from its build argument and ships no
``.git``, so git is only consulted in a working copy.
"""

import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path

CHECKOUT_DIRECTORY = Path(__file__).resolve().parent.parent
REPOSITORY_URL = "https://github.com/MartinWa/vinkoll"
STABLE_VERSION = r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
# What `git describe --tags --always --dirty` prints for a stable tag or for a bare commit.
DESCRIPTION = re.compile(
    rf"(?P<tag>{STABLE_VERSION})(-[0-9]+-g[0-9a-f]{{7,40}})?|(?P<commit>[0-9a-f]{{7,40}})"
)


@lru_cache(maxsize=1)
def app_version():
    """VINKOLL_VERSION wins; otherwise the checkout's tag, or "development"."""
    return os.environ.get("VINKOLL_VERSION") or checkout_version(CHECKOUT_DIRECTORY)


def checkout_version(directory):
    """A release tag such as 1.0.4, or "development" when git cannot say."""
    try:
        result = subprocess.run(
            [
                "git",
                "describe",
                "--tags",
                "--always",
                "--dirty",
                "--match",
                "[0-9]*.[0-9]*.[0-9]*",
            ],
            cwd=directory,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except OSError, subprocess.SubprocessError:
        return "development"
    description = result.stdout.strip()
    match = DESCRIPTION.fullmatch(description.removesuffix("-dirty"))
    if match is None:
        return "development"
    # A bare commit id is the source identity, never a release.
    return description if match.group("tag") else f"dev-{description}"
