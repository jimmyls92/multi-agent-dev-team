"""End-to-end tests: the real team on the three published tasks (C4.7, DEC-273).

Each test sends the published requirement unchanged to ``run()`` with real
models, then checks the code the Coder wrote with our own fixture, not with
the QA's tests. They call the real LLM (``--run-llm``) and take minutes.
Everything they write goes to ``tmp_path`` (the autouse fixtures of
``conftest.py``, response cache off); ``--evidence-dir <folder>`` copies the
code, the fixture output, the cost report and the run log there (DEC-281):

    pytest --run-llm tests/test_e2e.py --evidence-dir docs/evidence/c4_7
"""

import pytest

from orchestration.graph import run
from tests.api_fixture import check_in_process, check_real_server, find_api
from tests.e2e_fixtures import check_bst, check_linked_list, save_evidence

# The published task texts, word for word (docs/course_reference.txt).
BST_REQUIREMENT = (
    "Build a Python module that implements a binary search tree with insert, "
    "search, and in-order traversal methods, with full test coverage."
)
LINKED_LIST_REQUIREMENT = (
    "Implement a Python module that contains a linked list class with insert, "
    "delete, search, and reverse methods. All methods must be covered by tests."
)
API_REQUIREMENT = (
    "Build a REST API with two endpoints: GET /health (returns {status: ok}) and "
    "POST /echo (returns the JSON body it receives). Include basic input validation."
)


@pytest.fixture
def team(isolated_run, tmp_path, monkeypatch):
    """Gives the run a temporary QA folder next to the Coder's workspace.

    Args:
        isolated_run: The Coder's temporary workspace and in-memory memory.
        tmp_path: Pytest's per-test temporary directory.
        monkeypatch: Pytest's monkeypatch fixture.

    Returns:
        The Coder's workspace.
    """
    monkeypatch.setenv("QA_WORKSPACE_DIR", str(tmp_path / "workspace_qa"))
    return isolated_run


def _fixture_run(final, workspace, check, name, evidence_dir):
    """Runs a fixture on a finished run, saves the evidence and checks both.

    The evidence is saved before the assertions, so a failed run keeps it too.

    Args:
        final: The run's final state.
        workspace: The Coder's workspace.
        check: ``check_bst`` or ``check_linked_list``.
        name: Evidence subfolder.
        evidence_dir: The ``--evidence-dir`` folder, or None.
    """
    result = check(workspace)
    output = result.stdout + result.stderr
    save_evidence(evidence_dir, name, final, workspace, output)
    assert final.outcome == "success", "\n".join(final.progress)
    assert result.returncode == 0 and "FIXTURE OK" in result.stdout, output


@pytest.mark.llm
@pytest.mark.timeout(2400)
def test_ac_4_4_19_bst(team, evidence_dir):
    final = run(BST_REQUIREMENT)

    _fixture_run(final, team, check_bst, "bst", evidence_dir)


@pytest.mark.llm
@pytest.mark.timeout(2400)
def test_ac_4_4_20_linked_list(team, evidence_dir):
    final = run(LINKED_LIST_REQUIREMENT)

    _fixture_run(final, team, check_linked_list, "linked_list", evidence_dir)


@pytest.mark.llm
@pytest.mark.timeout(2400)
def test_ac_4_4_21_api(team, evidence_dir):
    final = run(API_REQUIREMENT)

    lines, passed = [], False
    try:
        api = team / find_api(final.code)
        in_process = check_in_process(api)
        lines.append(f"in process: return code {in_process.returncode}\n{in_process.stdout}{in_process.stderr}")
        check_real_server(api)
        lines.append("real server: GET /health, POST /echo and the invalid bodies answered as expected")
        passed = in_process.returncode == 0 and "FIXTURE OK" in in_process.stdout
    except AssertionError as exc:
        lines.append(f"FIXTURE FAILED: {exc}")
    save_evidence(evidence_dir, "api", final, team, "\n".join(lines) + "\n")

    assert final.outcome == "success", "\n".join(final.progress)
    assert passed, "\n".join(lines)
