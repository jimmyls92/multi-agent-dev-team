from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, List, Optional, TypeVar

T = TypeVar("T")


@dataclass
class _Node(Generic[T]):
    value: T
    left: Optional["_Node[T]"] = None
    right: Optional["_Node[T]"] = None


class BinarySearchTree(Generic[T]):
    def __init__(self) -> None:
        self._root: Optional[_Node[T]] = None

    def _compare(self, left: T, right: T) -> int:
        try:
            if left < right:
                return -1
            if left > right:
                return 1
            return 0
        except TypeError as exc:
            raise TypeError("values must be mutually comparable") from exc

    def insert(self, value: T) -> None:
        if self._root is None:
            self._root = _Node(value)
            return

        current = self._root
        while True:
            comparison = self._compare(value, current.value)
            if comparison < 0:
                if current.left is None:
                    current.left = _Node(value)
                    return
                current = current.left
            elif comparison > 0:
                if current.right is None:
                    current.right = _Node(value)
                    return
                current = current.right
            else:
                return

    def search(self, value: T) -> bool:
        current = self._root
        while current is not None:
            comparison = self._compare(value, current.value)
            if comparison < 0:
                current = current.left
            elif comparison > 0:
                current = current.right
            else:
                return True
        return False

    def in_order_traversal(self) -> List[T]:
        result: List[T] = []

        def traverse(node: Optional[_Node[T]]) -> None:
            if node is None:
                return
            traverse(node.left)
            result.append(node.value)
            traverse(node.right)

        traverse(self._root)
        return result
