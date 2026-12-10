from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class BSTNode:
    value: int
    left: Optional["BSTNode"] = None
    right: Optional["BSTNode"] = None


class BST:
    def __init__(self) -> None:
        self.root: Optional[BSTNode] = None

    def insert(self, value: int) -> None:
        if self.root is None:
            self.root = BSTNode(value)
            return

        current = self.root
        while True:
            if value < current.value:
                if current.left is None:
                    current.left = BSTNode(value)
                    return
                current = current.left
            elif value > current.value:
                if current.right is None:
                    current.right = BSTNode(value)
                    return
                current = current.right
            else:
                return

    def search(self, value: int) -> bool:
        current = self.root
        while current is not None:
            if value < current.value:
                current = current.left
            elif value > current.value:
                current = current.right
            else:
                return True
        return False

    def inorder(self) -> list[int]:
        result: list[int] = []

        def visit(node: Optional[BSTNode]) -> None:
            if node is None:
                return
            visit(node.left)
            result.append(node.value)
            visit(node.right)

        visit(self.root)
        return result


def _self_check() -> None:
    bst = BST()
    for value in (5, 3, 7, 2, 4, 6, 8):
        bst.insert(value)

    assert bst.root is not None and bst.root.value == 5
    assert bst.root.left is not None and bst.root.left.value == 3
    assert bst.root.right is not None and bst.root.right.value == 7
    assert bst.root.left.left is not None and bst.root.left.left.value == 2
    assert bst.root.left.right is not None and bst.root.left.right.value == 4
    assert bst.root.right.left is not None and bst.root.right.left.value == 6
    assert bst.root.right.right is not None and bst.root.right.right.value == 8

    before_left = bst.root.left
    before_right = bst.root.right
    bst.insert(7)
    assert bst.root.left is before_left
    assert bst.root.right is before_right
    assert bst.root.right.value == 7
    assert bst.root.right.left is not None and bst.root.right.left.value == 6
    assert bst.root.right.right is not None and bst.root.right.right.value == 8

    assert bst.search(4)
    assert not BST().search(9)

    bst2 = BST()
    for value in (5, 3, 7, 2, 4, 6, 8):
        bst2.insert(value)
    assert bst2.inorder() == [2, 3, 4, 5, 6, 7, 8]


if __name__ == "__main__":
    _self_check()
    print("bst.py self-checks passed")
