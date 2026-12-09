"""Binary search tree implementation with insert, search, and in-order traversal."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, List, Optional, TypeVar

T = TypeVar("T")


@dataclass
class Node(Generic[T]):
    value: T
    left: Optional["Node[T]"] = None
    right: Optional["Node[T]"] = None


class BinarySearchTree(Generic[T]):
    def __init__(self) -> None:
        self.root: Optional[Node[T]] = None

    def insert(self, value: T) -> None:
        if self.root is None:
            self.root = Node(value)
            return

        current = self.root
        while True:
            if value < current.value:
                if current.left is None:
                    current.left = Node(value)
                    return
                current = current.left
            else:
                if current.right is None:
                    current.right = Node(value)
                    return
                current = current.right

    def search(self, value: T) -> bool:
        current = self.root
        while current is not None:
            if value < current.value:
                current = current.left
            elif value > current.value:
                current = current.right
            else:
                return True
        return False

    def in_order_traversal(self) -> List[T]:
        result: List[T] = []

        def _traverse(node: Optional[Node[T]]) -> None:
            if node is None:
                return
            _traverse(node.left)
            result.append(node.value)
            _traverse(node.right)

        _traverse(self.root)
        return result

    def inorder_traversal(self) -> List[T]:
        return self.in_order_traversal()
