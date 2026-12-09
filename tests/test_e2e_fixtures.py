"""Tests for the end-to-end fixtures and the evidence helper (DEC-280, DEC-281).

Each fixture must pass a correct implementation written with other file,
class and method names than ours, and fail each broken one.
"""

import json

import pytest

from orchestration.state import RunFiles
from tests.coder_helpers import two_task_state
from tests.e2e_fixtures import check_bst, check_linked_list, save_evidence

BST_REFERENCE = '''
class _Node:
    def __init__(self, key):
        self.key, self.left, self.right = key, None, None


class SortedTree:
    def __init__(self):
        self.root = None

    def insert(self, key):
        if self.root is None:
            self.root = _Node(key)
            return
        node = self.root
        while True:
            side = "left" if key < node.key else "right"
            if getattr(node, side) is None:
                setattr(node, side, _Node(key))
                return
            node = getattr(node, side)

    def search(self, key):
        node = self.root
        while node is not None and node.key != key:
            node = node.left if key < node.key else node.right
        return node

    def in_order_walk(self):
        def walk(node):
            if node is not None:
                yield from walk(node.left)
                yield node.key
                yield from walk(node.right)
        return list(walk(self.root))
'''

BST_DATACLASS = """
from __future__ import annotations
from dataclasses import dataclass


@dataclass
class Leaf:
    item: int
    left: Leaf | None = None
    right: Leaf | None = None


class Index:
    def __init__(self):
        self._root: Leaf | None = None

    def insert(self, item: int) -> None:
        self._root = self._put(self._root, item)

    def _put(self, leaf, item):
        if leaf is None:
            return Leaf(item)
        if item < leaf.item:
            leaf.left = self._put(leaf.left, item)
        elif item > leaf.item:
            leaf.right = self._put(leaf.right, item)
        return leaf

    def search(self, item: int) -> bool:
        leaf = self._root
        while leaf is not None and leaf.item != item:
            leaf = leaf.left if item < leaf.item else leaf.right
        return leaf is not None

    def inorder(self):
        out = []
        self._collect_in_order(self._root, out)
        return out

    def _collect_in_order(self, leaf, out):
        if leaf:
            self._collect_in_order(leaf.left, out)
            out.append(leaf.item)
            self._collect_in_order(leaf.right, out)
"""
"""A BST built on a dataclass, which needs its module in ``sys.modules``, with a
private recursive helper that also has "order" in its name."""

BST_BROKEN = {
    "unsorted-in-order": BST_REFERENCE.replace(
        "return list(walk(self.root))", "return list(self.inserted)"
    ).replace("self.root = None\n", "self.root = None\n        self.inserted = []\n", 1).replace(
        "def insert(self, key):\n", "def insert(self, key):\n        self.inserted.append(key)\n"
    ),
    "search-always-true": BST_REFERENCE.replace("        return node\n", "        return True\n"),
}

LINKED_LIST_REFERENCE = '''
class Chain:
    def __init__(self):
        self._items = []

    def __iter__(self):
        return iter(list(self._items))

    def insert(self, value):
        self._items.append(value)

    def delete(self, value):
        if value in self._items:
            self._items.remove(value)

    def search(self, value):
        return value in self._items

    def reverse(self):
        self._items.reverse()
'''

LINKED_LIST_NODES = '''
class Cell:
    def __init__(self, data, next=None):
        self.data, self.next = data, next


class Sequence:
    """Prepends, raises ValueError on a missing delete, returns a new list on reverse."""

    def __init__(self):
        self.head = None

    def insert(self, data):
        self.head = Cell(data, self.head)

    def delete(self, data):
        previous, node = None, self.head
        while node is not None and node.data != data:
            previous, node = node, node.next
        if node is None:
            raise ValueError(f"{data} not in list")
        if previous is None:
            self.head = node.next
        else:
            previous.next = node.next

    def search(self, data):
        node = self.head
        while node is not None:
            if node.data == data:
                return node
            node = node.next
        return None

    def reverse(self):
        result, node = Sequence(), self.head
        while node is not None:
            result.insert(node.data)
            node = node.next
        return result
'''

LINKED_LIST_BROKEN = {
    "reverse-loses-a-node": LINKED_LIST_REFERENCE.replace(
        "self._items.reverse()", "self._items = self._items[:0:-1]"
    ),
    "delete-missing-raises": LINKED_LIST_REFERENCE.replace(
        "        if value in self._items:\n            self._items.remove(value)",
        "        self._items.remove(value) if value in self._items else self._boom()",
    ) + "\n    def _boom(self):\n        raise RuntimeError('missing')\n",
}


def _workspace(tmp_path, files: dict[str, str]):
    """Returns a workspace folder holding the given files.

    Args:
        tmp_path: Pytest's per-test temporary directory.
        files: Relative path to content.

    Returns:
        The workspace folder.
    """
    workspace = tmp_path / "generated"
    for path, content in files.items():
        (workspace / path).parent.mkdir(parents=True, exist_ok=True)
        (workspace / path).write_text(content, encoding="utf-8")
    return workspace


def _passes(check) -> bool:
    """Returns whether a fixture run passed.

    Args:
        check: The finished fixture subprocess.

    Returns:
        True on return code 0 with ``FIXTURE OK`` printed.
    """
    return check.returncode == 0 and "FIXTURE OK" in check.stdout


# --- AC-4.4-18 --------------------------------------------------------------

REASONS = {
    "bst-unsorted-in-order": "in_order_walk() gave",
    "bst-search-always-true": "search on an empty tree found",
    "linked-list-reverse-loses-a-node": "reverse gave",
    "linked-list-delete-missing-raises": "RuntimeError: missing",
}
"""What each broken implementation must fail on, so it fails for its own fault."""

CASES = [
    ("bst", check_bst, {"pkg/tree_store.py": BST_REFERENCE}),
    ("bst-dataclass", check_bst, {"index.py": BST_DATACLASS}),
    *[(f"bst-{name}", check_bst, {"tree_store.py": code}) for name, code in BST_BROKEN.items()],
    ("linked-list", check_linked_list, {"chain.py": LINKED_LIST_REFERENCE}),
    ("linked-list-nodes", check_linked_list, {"seq.py": LINKED_LIST_NODES}),
    *[(f"linked-list-{name}", check_linked_list, {"chain.py": code})
      for name, code in LINKED_LIST_BROKEN.items()],
]


@pytest.mark.parametrize("case, check, files", CASES, ids=[c[0] for c in CASES])
def test_ac_4_4_18_fixture_tells_apart(tmp_path, case, check, files):
    tests = {"test_other.py": "import pytest\n", **files}

    result = check(_workspace(tmp_path, tests))

    output = result.stdout + result.stderr
    reason = REASONS.get(case)
    assert _passes(result) is (reason is None), output
    assert reason is None or reason in output, output


@pytest.mark.parametrize("check, wanted", [
    (check_bst, "insert, search, *order*"),
    (check_linked_list, "insert, delete, search, reverse"),
], ids=["bst", "linked-list"])
def test_ac_4_4_18_no_match_names_what_it_wanted(tmp_path, check, wanted):
    files = {"other.py": "class Bag:\n    def insert(self, value):\n        pass\n"}

    result = check(_workspace(tmp_path, files))

    assert result.returncode == 2
    assert f"FIXTURE NO MATCH: no class with methods {wanted}" in result.stdout


# --- AC-4.4-22 --------------------------------------------------------------


def test_ac_4_4_22_evidence_only_on_request(tmp_path):
    workspace = _workspace(tmp_path, {"app.py": "print('hi')\n", "lib/util.py": "X = 1\n"})
    (tmp_path / "run.jsonl").write_text('{"event": "start"}\n', encoding="utf-8")
    (tmp_path / "cost.json").write_text(json.dumps({"total": 1}), encoding="utf-8")
    files = RunFiles(run_id="r1", run_log=str(tmp_path / "run.jsonl"), cost_report=str(tmp_path / "cost.json"))
    state = two_task_state(
        code={"app.py": "print('hi')\n", "lib/util.py": "X = 1\n"}, run_files=files
    )
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))

    assert save_evidence(None, "bst", state, workspace, "FIXTURE OK\n") is None
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == before

    target = save_evidence(tmp_path / "evidence", "bst", state, workspace, "FIXTURE OK\n")

    written = sorted(str(p.relative_to(target)).replace("\\", "/") for p in target.rglob("*") if p.is_file())
    assert written == ["code/app.py", "code/lib/util.py", "cost_report.json", "fixture.txt", "run_log.jsonl"]
    assert (target / "code/lib/util.py").read_text(encoding="utf-8") == "X = 1\n"
    assert (target / "fixture.txt").read_text(encoding="utf-8") == "FIXTURE OK\n"

    traced = save_evidence(tmp_path / "evidence", "bst", state, workspace, f"File {workspace}/bst.py\n")
    assert (traced / "fixture.txt").read_text(encoding="utf-8") == "File <workspace>/bst.py\n"
    assert json.loads((target / "cost_report.json").read_text(encoding="utf-8")) == {"total": 1}
