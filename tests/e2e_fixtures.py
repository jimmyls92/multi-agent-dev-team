"""Behaviour fixtures of the published BST and linked-list tasks (C4.7, DEC-280).

The published texts name neither the file nor the class, so the fixture
looks in the Coder's workspace for the class that has the required methods
and checks what it does:

- BST: ``insert``, ``search`` and a method whose name has "order"; values
  come back sorted (with or without duplicates), present values are found,
  missing ones are not, and an empty tree gives nothing.
- Linked list: ``insert``, ``delete``, ``search`` and ``reverse``; values
  are read through ``__iter__``, a list method or the ``head``/``next``
  nodes; ``insert`` may append or prepend, ``reverse`` may work in place or
  return a new list, and deleting a missing value leaves the list as it was
  (returning or raising ``ValueError``/``LookupError``).

The check runs this file as a script in a subprocess with a timeout, so
generated code never runs in the test process. ``save_evidence`` copies a
run's files to ``--evidence-dir`` (DEC-281).

Typical usage example:

    check = check_bst(workspace)
    assert check.returncode == 0 and "FIXTURE OK" in check.stdout
"""

from __future__ import annotations

import importlib.util
import inspect
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from orchestration.state import ProjectState

CHECK_TIMEOUT = 30
"""Seconds the whole check may take in its subprocess."""

BST_METHODS = ("insert", "search", "*order*")
LINKED_LIST_METHODS = ("insert", "delete", "search", "reverse")
LIST_READERS = ("to_list", "to_array", "as_list", "tolist", "values", "traverse", "display")
VALUE_FIELDS = ("value", "data", "val", "key", "_value", "_data")
MISSING_DELETE_ERRORS = (ValueError, LookupError)  # DEC-285


def check_bst(workspace: Path) -> subprocess.CompletedProcess:
    """Returns the result of the BST fixture on the code in a workspace.

    Args:
        workspace: The Coder's workspace after the run.

    Returns:
        The finished subprocess; return code 0 and ``FIXTURE OK`` in its
        output when every check passed.
    """
    return _check("bst", workspace)


def check_linked_list(workspace: Path) -> subprocess.CompletedProcess:
    """Returns the result of the linked-list fixture on the code in a workspace.

    Args:
        workspace: The Coder's workspace after the run.

    Returns:
        The finished subprocess; return code 0 and ``FIXTURE OK`` in its
        output when every check passed.
    """
    return _check("linked_list", workspace)


def _check(kind: str, workspace: Path) -> subprocess.CompletedProcess:
    """Runs this file as a script on a workspace.

    Args:
        kind: ``bst`` or ``linked_list``.
        workspace: Folder with the generated code.

    Returns:
        The finished subprocess, its output captured as text.
    """
    return subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), kind, str(workspace)],
        cwd=workspace,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=CHECK_TIMEOUT,
    )


def save_evidence(
    folder: Path | None, name: str, state: ProjectState, workspace: Path, fixture_output: str
) -> Path | None:
    """Copies one end-to-end run's evidence to ``folder / name`` (DEC-281).

    The target is emptied first, so it always holds one run: the generated
    files under ``code/``, ``fixture.txt`` (with the workspace and repo paths
    replaced by ``<workspace>`` and ``<repo>``), ``cost_report.json`` and
    ``run_log.jsonl``.

    Args:
        folder: The ``--evidence-dir`` folder, or None to write nothing.
        name: Subfolder for this task, such as ``bst``.
        state: The run's final state; its ``code`` and ``run_files`` are copied.
        workspace: The Coder's workspace, where the generated files are.
        fixture_output: What the fixture printed.

    Returns:
        The folder written, or None when no folder was given.
    """
    if folder is None:
        return None
    target = folder / name
    shutil.rmtree(target, ignore_errors=True)
    for path in state.code:
        destination = target / "code" / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(workspace / path, destination)
    target.mkdir(parents=True, exist_ok=True)
    # DEC-199: no local path in the evidence.
    repo = str(Path(__file__).resolve().parent.parent)
    output = fixture_output.replace(str(workspace), "<workspace>").replace(repo, "<repo>")
    (target / "fixture.txt").write_text(output, encoding="utf-8")
    if state.run_files is not None:
        shutil.copyfile(state.run_files.cost_report, target / "cost_report.json")
        shutil.copyfile(state.run_files.run_log, target / "run_log.jsonl")
    return target


# --- The check itself: runs in the subprocess --------------------------------


def _has(cls: type, pattern: str) -> bool:
    """Returns whether a class has a public method matching a name pattern.

    Args:
        cls: The class.
        pattern: A method name, or ``*part*`` for any public name containing
            ``part``.

    Returns:
        True if such a method exists.
    """
    if pattern.startswith("*"):
        part = pattern.strip("*")
        return any(part in name.lower() and callable(getattr(cls, name)) and not name.startswith("_")
                   for name in dir(cls))
    return callable(getattr(cls, pattern, None))


def _find_class(workspace: Path, methods: tuple[str, ...]) -> type:
    """Returns the first class in the workspace's modules that has every method.

    Test files are skipped; a module that fails to import is reported and
    skipped.

    Args:
        workspace: Folder with the generated code.
        methods: Method name patterns, as ``_has`` takes them.

    Returns:
        The class.

    Raises:
        SystemExit: With code 2 and a message naming the methods, when no
            class matches.
    """
    sys.path.insert(0, str(workspace))
    for path in sorted(workspace.rglob("*.py")):
        if path.name.startswith("test_") or path.name.endswith("_test.py") or path.name == "conftest.py":
            continue
        try:
            spec = importlib.util.spec_from_file_location(f"generated_{path.stem}", path)
            module = importlib.util.module_from_spec(spec)
            # Registered before it runs, as a normal import does: dataclasses
            # and typing look the module up in sys.modules.
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
        except Exception as exc:  # noqa: BLE001 - a broken module is reported, not fatal
            print(f"skipped {path.name}: {type(exc).__name__}: {exc}")
            continue
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ == module.__name__ and all(_has(cls, m) for m in methods):
                print(f"found {cls.__name__} in {path.relative_to(workspace)}")
                return cls
    print(f"FIXTURE NO MATCH: no class with methods {', '.join(methods)} in {workspace}")
    raise SystemExit(2)


def _plain(item: Any) -> Any:
    """Returns the value an item stands for: itself, or the value field of a node.

    Args:
        item: An element yielded by the generated code.

    Returns:
        The plain value.
    """
    for field in VALUE_FIELDS:
        if hasattr(item, field) and not callable(getattr(item, field)):
            return getattr(item, field)
    return item


def _order_method(cls: type) -> str:
    """Returns the name of the BST's public traversal method, preferring an in-order one.

    Private helpers (``_collect_in_order``) are skipped: they take the
    recursion's arguments.

    Args:
        cls: The BST class.

    Returns:
        The method name.
    """
    names = [n for n in dir(cls) if "order" in n.lower() and not n.startswith("_")]
    inorder = [n for n in names if "in" in n.lower().replace("order", "")]
    return (inorder or names)[0]


def _check_bst(cls: type) -> None:
    """Checks the BST behaviours; an AssertionError names the one that failed.

    Args:
        cls: The BST class.
    """
    order = _order_method(cls)

    def traverse(tree: Any) -> list:
        """Returns the values of the tree's traversal as a plain list."""
        result = getattr(tree, order)()
        assert result is not None, f"{order}() returned None, expected the values"
        return [_plain(item) for item in result]

    empty = cls()
    assert traverse(empty) == [], f"empty tree: {traverse(empty)}"
    assert not empty.search(5), "search on an empty tree found 5"
    print("ok: empty tree")

    values = [50, 30, 70, 20, 40, 60, 80, 30]
    tree = cls()
    for value in values:
        tree.insert(value)
    walked = traverse(tree)
    assert walked in (sorted(values), sorted(set(values))), f"{order}() gave {walked}"
    print(f"ok: {order}() gives {walked}")
    for value in set(values):
        assert tree.search(value), f"search({value}) did not find an inserted value"
    for value in (25, 0, 100):
        assert not tree.search(value), f"search({value}) found a value never inserted"
    print("ok: search finds the inserted values and nothing else")


def _reader(cls: type):
    """Returns a function that reads a linked list's values as a plain list.

    Tries ``__iter__``, then a list method (``LIST_READERS``), then a walk
    from ``head`` through ``next``.

    Args:
        cls: The linked-list class.

    Returns:
        The reader.

    Raises:
        SystemExit: With code 2 and the ways it tried, when none works.
    """
    probe = cls()
    probe.insert(1)
    if hasattr(cls, "__iter__"):
        print("reads values with __iter__")
        return lambda ll: [_plain(item) for item in ll]
    for name in LIST_READERS:
        if callable(getattr(probe, name, None)) and isinstance(getattr(probe, name)(), (list, tuple)):
            print(f"reads values with {name}()")
            return lambda ll, name=name: [_plain(item) for item in getattr(ll, name)()]
    for head in ("head", "_head", "first"):
        if hasattr(probe, head):
            def walk(ll, head=head) -> list:
                """Returns the values from the head node to the end."""
                found, node = [], getattr(ll, head)
                while node is not None:
                    found.append(_plain(node))
                    node = getattr(node, "next", None) if hasattr(node, "next") else getattr(node, "_next", None)
                return found
            print(f"reads values by walking {head}.next")
            return walk
    print(f"FIXTURE CANNOT READ: tried __iter__, {', '.join(LIST_READERS)} and head/next")
    raise SystemExit(2)


def _check_linked_list(cls: type) -> None:
    """Checks the linked-list behaviours; an AssertionError names the one that failed.

    Args:
        cls: The linked-list class.
    """
    read = _reader(cls)

    def delete_missing(ll: Any, value: int) -> None:
        """Deletes a value not in the list and checks nothing changed."""
        before = read(ll)
        try:
            ll.delete(value)
        except MISSING_DELETE_ERRORS:
            pass
        assert read(ll) == before, f"delete({value}) of a missing value changed {before} to {read(ll)}"

    empty = cls()
    assert read(empty) == [], f"empty list: {read(empty)}"
    assert not empty.search(1), "search on an empty list found 1"
    delete_missing(empty, 1)
    print("ok: empty list")

    ll = cls()
    for value in (1, 2, 3, 4, 5):
        ll.insert(value)
    current = read(ll)
    assert current in ([1, 2, 3, 4, 5], [5, 4, 3, 2, 1]), f"after inserting 1..5: {current}"
    print(f"ok: insert gives {current}")
    assert ll.search(3) and not ll.search(9), "search(3) must find, search(9) must not"
    print("ok: search")

    for value in (3, current[0], current[-1]):  # middle, head, tail
        ll.delete(value)
        current = [v for v in current if v != value]
        assert read(ll) == current, f"after delete({value}): {read(ll)}, expected {current}"
    delete_missing(ll, 9)
    print(f"ok: delete of middle, head and tail gives {current}; a missing value changes nothing")

    returned = ll.reverse()
    reversed_list = returned if isinstance(returned, cls) else ll
    assert read(reversed_list) == current[::-1], f"reverse gave {read(reversed_list)}, expected {current[::-1]}"
    print(f"ok: reverse gives {current[::-1]}")


def _main(argv: list[str]) -> None:
    """Runs one fixture on a workspace: ``e2e_fixtures.py <bst|linked_list> <workspace>``.

    Args:
        argv: The command-line arguments after the script name.
    """
    kind, workspace = argv[0], Path(argv[1]).resolve()
    if kind == "bst":
        _check_bst(_find_class(workspace, BST_METHODS))
    else:
        _check_linked_list(_find_class(workspace, LINKED_LIST_METHODS))
    print("FIXTURE OK")


if __name__ == "__main__":
    _main(sys.argv[1:])
