"""Checks that the documentation points at files that exist (C4.9, DEC-279).

The evidence index must list every evidence file under its criterion, and
every repository path the README names must exist, so an assessor who
follows the documentation never meets a dead path.
"""

import re
from pathlib import Path

from orchestration.workspace import REPO_ROOT

EVIDENCE = REPO_ROOT / "docs" / "evidence"
CRITERION_FOLDER = re.compile(r"c\d+_\d+")
# Folders a run creates; the README names them before any run has made them.
MADE_BY_RUNS = {"docs/run_logs", "docs/cost_reports"}
REPO_PREFIXES = ("docs/", "tests/", "agents/", "orchestration/", "tools/")


def _readme_paths(text: str) -> set[str]:
    """Returns the repository paths a markdown text names.

    A path is a backticked span or a link target that starts with one of
    ``REPO_PREFIXES``; a ``::test`` suffix is dropped, and placeholders
    (``<...>``, ``*``, ``…``) are skipped.

    Args:
        text: The markdown text.

    Returns:
        The paths, without a trailing slash.
    """
    found = set()
    for candidate in re.findall(r"`([^`\s]+)`", text) + re.findall(r"\]\(([^)\s]+)\)", text):
        path = candidate.split("::")[0].rstrip("/")
        if path.startswith(REPO_PREFIXES) and not any(mark in path for mark in "<*…"):
            found.add(path)
    return found


def test_ac_4_4_1_evidence_index_matches_folder():
    index = (EVIDENCE / "README.md").read_text(encoding="utf-8")
    files = {p.relative_to(EVIDENCE).as_posix() for p in EVIDENCE.rglob("*") if p.is_file()} - {"README.md"}

    listed = set(re.findall(r"`(c\d+_\d+/[^`]+)`", index))

    assert files, "no evidence files"
    assert [p for p in files if "/" not in p or not CRITERION_FOLDER.fullmatch(p.split("/")[0])] == []
    assert files - listed == set(), "evidence files missing from the index"
    assert listed - files == set(), "index entries with no file"


def test_ac_4_4_2_readme_paths_exist():
    paths = _readme_paths((REPO_ROOT / "README.md").read_text(encoding="utf-8"))

    missing = sorted(p for p in paths if not (REPO_ROOT / p).exists() and p not in MADE_BY_RUNS)

    assert len(paths) > 20
    assert missing == []
