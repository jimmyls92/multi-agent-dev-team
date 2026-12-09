"""Mocked tests of the tools' safety rules (C1.3, C4.6, Lab 4.4, DEC-274).

Every call goes through ``TOOL_HANDLERS``, the layer that validates the
LLM's arguments, with a temporary workspace; scripts really run in a
subprocess.
"""

import os
import sys
import time

import pytest

import tools.file_io
from tools.code_executor import MAX_OUTPUT_CHARS
from tools.handlers import TOOL_HANDLERS

SECRET = "top secret content"


@pytest.fixture
def outside(tmp_path, workspace):
    """Creates files outside the workspace and a symlink to them inside it.

    Args:
        tmp_path: Pytest's per-test temporary directory.
        workspace: The temporary workspace.

    Returns:
        The folder outside the workspace: ``secret.txt`` and ``evil.py``,
        which would write ``ran.txt`` next to itself.
    """
    folder = tmp_path / "outside"
    folder.mkdir()
    (folder / "secret.txt").write_text(SECRET, encoding="utf-8")
    (folder / "evil.py").write_text(
        "from pathlib import Path\nPath(__file__).with_name('ran.txt').write_text('ran')\n", encoding="utf-8"
    )
    (workspace / "link.txt").symlink_to(folder / "secret.txt")
    (workspace / "link.py").symlink_to(folder / "evil.py")
    return folder


def _path_to(kind: str, target, workspace) -> str:
    """Returns a path that resolves to ``target`` outside the workspace.

    Args:
        kind: ``dotdot`` (relative with ``../``), ``absolute`` or ``symlink``.
        target: The file outside the workspace.
        workspace: The workspace.

    Returns:
        The path as the LLM would send it.
    """
    if kind == "dotdot":
        return os.path.relpath(target, workspace)
    if kind == "absolute":
        return str(target)
    return "link.py" if target.suffix == ".py" else "link.txt"


def _run(script: str, workspace, name: str = "script.py", timeout: int | None = None) -> str:
    """Writes a script into the workspace and runs it through the handler.

    Args:
        script: The script's code.
        workspace: The workspace.
        name: The script's path inside the workspace.
        timeout: The timeout to ask for; None uses the default.

    Returns:
        What ``exec_python`` returns to the agent.
    """
    path = workspace / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(script, encoding="utf-8")
    args = {"path": name} if timeout is None else {"path": name, "timeout": timeout}
    return TOOL_HANDLERS["exec_python"](**args)


@pytest.mark.parametrize("kind", ["dotdot", "absolute", "symlink"])
def test_ac_4_4_7_path_outside_workspace(outside, workspace, kind):
    secret, evil = outside / "secret.txt", outside / "evil.py"

    read = TOOL_HANDLERS["read_file"](path=_path_to(kind, secret, workspace))
    written = TOOL_HANDLERS["write_file"](path=_path_to(kind, secret, workspace), content="overwritten")
    executed = TOOL_HANDLERS["exec_python"](path=_path_to(kind, evil, workspace))

    for result in (read, written, executed):
        assert result.startswith("Error: invalid arguments")
        assert "outside the workspace" in result
    assert SECRET not in read
    assert secret.read_text(encoding="utf-8") == SECRET
    assert not (outside / "ran.txt").exists()


def test_ac_4_4_8_script_env_allowlist(workspace, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-fake")
    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2-fake")
    monkeypatch.setenv("DATABASE_URL", "postgres://user:pw@host/db")

    output = _run("import os\nprint('\\n'.join(sorted(os.environ)))\n", workspace)

    names = set(output.split())
    assert not names & {"OPENROUTER_API_KEY", "LANGSMITH_API_KEY", "DATABASE_URL"}
    assert "fake" not in output and "pw@host" not in output
    allowed = {"PATH", "HOME", "LANG", "TMPDIR", "PYTHONIOENCODING"}
    assert {n for n in names if n not in allowed and not n.startswith("LC_")} <= {"PWD", "SHLVL", "_"}


def test_ac_4_4_9_script_cwd(workspace):
    (workspace / "pkg").mkdir()
    (workspace / "pkg" / "data.txt").write_text("sibling data", encoding="utf-8")

    output = _run("import os\nprint(os.getcwd())\nprint(open('data.txt').read())\n", workspace, "pkg/main.py")

    cwd, data = output.strip().splitlines()
    assert os.path.realpath(cwd) == os.path.realpath(workspace / "pkg")
    assert data == "sibling data"


def test_ac_4_4_10_exec_output_rules(workspace):
    start = time.monotonic()
    waiting = _run("name = input('name? ')\nprint(name)\n", workspace, "ask.py", timeout=10)
    elapsed = time.monotonic() - start
    silent = _run("x = 1\n", workspace, "silent.py")
    long = _run("print('x' * 5000)\nraise ValueError('the real error at the end')\n", workspace, "long.py")

    assert elapsed < 5
    assert "EOFError" in waiting and "timeout" not in waiting
    assert silent == "Script ran successfully with no output."
    assert long.startswith("Error (exit code 1):")
    assert "[output truncated]" in long
    assert long.rstrip().endswith("ValueError: the real error at the end")
    assert len(long) < MAX_OUTPUT_CHARS + 100


def test_ac_4_4_11_read_cap(workspace, monkeypatch):
    monkeypatch.setattr(tools.file_io, "READ_MAX_CHARS", 100)
    (workspace / "big.txt").write_text("a" * 100 + "b" * 50, encoding="utf-8")
    (workspace / "fits.txt").write_text("a" * 100, encoding="utf-8")

    big = TOOL_HANDLERS["read_file"](path="big.txt")
    fits = TOOL_HANDLERS["read_file"](path="fits.txt")

    assert big.startswith("a" * 100)
    assert "b" not in big
    assert "[truncated: file is longer than 100 characters]" in big
    assert fits == "a" * 100


# Without the group kill the child keeps the pipes open and the call never
# returns, so a regression shows as this timeout (DEC-044).
@pytest.mark.timeout(15)
@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX only (DEC-044)")
def test_ac_4_4_12_timeout_kills_group(workspace):
    script = (
        "import subprocess, sys, time\n"
        "child = 'import time\\nwhile True:\\n    open(\"tick.log\", \"a\").write(\"x\\\\n\")\\n    time.sleep(0.1)\\n'\n"
        "subprocess.Popen([sys.executable, '-c', child])\n"
        "time.sleep(30)\n"
    )

    output = _run(script, workspace, "spawner.py", timeout=1)

    assert "exceeded timeout of 1s and was killed" in output
    tick = workspace / "tick.log"
    size = tick.stat().st_size
    time.sleep(0.5)
    assert size > 0
    assert tick.stat().st_size == size
