"""Binary search tree implementation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Generator, Optional


@dataclass
class _Node:
    value: Any
    left: Optional[_Node] = None
    right: Optional[_Node] = None


class BinarySearchTree:
    def __init__(self) -> None:
        self._root: Optional[_Node] = None

    def insert(self, value: Any) -> None:
        if self._root is None:
            self._root = _Node(value)
            return

        current = self._root
        while True:
            if value < current.value:
                if current.left is None:
                    current.left = _Node(value)
                    return
                current = current.left
            else:
                if current.right is None:
                    current.right = _Node(value)
                    return
                current = current.right

    def search(self, value: Any) -> bool:
        current = self._root
        while current is not None:
            if value == current.value:
                return True
            if value < current.value:
                current = current.left
            else:
                current = current.right
        return False

    def in_order_traversal(self) -> list[Any]:
        values: list[Any] = []

        def traverse(node: Optional[_Node]) -> None:
            if node is None:
                return
            traverse(node.left)
            values.append(node.value)
            traverse(node.right)

        traverse(self._root)
        return values

    def inorder(self) -> Generator[Any, None, None]:
        yield from self.in_order_traversal()
