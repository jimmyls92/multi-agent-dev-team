"""Tests that the dependency files pin the versions the suite runs with (DEC-277, DEC-284)."""

import re
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;]+)$")
"""A pinned requirement: ``name==version``, nothing else."""


def _normalized(name: str) -> str:
    """Returns a package name in its normalized form (PEP 503).

    Args:
        name: Name as written in a requirements file.

    Returns:
        The name in lowercase with runs of ``-``, ``_`` and ``.`` as one ``-``.
    """
    return re.sub(r"[-_.]+", "-", name).lower()


def _read(path: Path) -> tuple[dict[str, str], list[str], list[str]]:
    """Parses a requirements file.

    Args:
        path: The file.

    Returns:
        The pins (normalized name to version), the option lines such as
        ``-c constraints.txt``, and the lines that are not pinned with ``==``.
    """
    pins: dict[str, str] = {}
    options: list[str] = []
    unpinned: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("-"):
            options.append(line)
        elif match := PIN.match(line):
            pins[_normalized(match.group(1))] = match.group(2)
        else:
            unpinned.append(line)
    return pins, options, unpinned


def _installed(name: str) -> str | None:
    """Returns the installed version of a package, or None if it is not installed.

    Args:
        name: Package name.

    Returns:
        The version, or None.
    """
    try:
        return version(name)
    except PackageNotFoundError:
        return None


def test_ac_4_4_17_pins_match_installed():
    direct, options, unpinned = _read(ROOT / "requirements.txt")
    constraints, constraint_options, constraint_unpinned = _read(ROOT / "constraints.txt")

    assert unpinned == [] and constraint_unpinned == [] and constraint_options == []
    assert options == ["-c constraints.txt"]
    assert len(direct) >= 10 and len(constraints) > len(direct)
    assert {name: constraints.get(name) for name in direct} == direct

    for name in direct:
        assert _installed(name) == direct[name], name
    # A constraint only bounds a version: a package missing on this platform is fine.
    drift = {
        name: (pinned, found) for name, pinned in constraints.items()
        if (found := _installed(name)) is not None and found != pinned
    }
    assert drift == {}
