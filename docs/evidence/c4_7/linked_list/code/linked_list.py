from __future__ import annotations

from collections.abc import Iterator


class _Node:
    """Internal singly linked list node."""

    __slots__ = ("value", "next")

    def __init__(self, value: object, next: _Node | None = None) -> None:
        self.value = value
        self.next = next


class LinkedList:
    """A simple singly linked list with tail-appending insert."""

    def __init__(self) -> None:
        self._head: _Node | None = None
        self._tail: _Node | None = None
        self._size: int = 0

    def insert(self, value: object) -> LinkedList:
        """Append value to the end of the list."""
        node = _Node(value)
        if self._head is None:
            self._head = node
            self._tail = node
        else:
            self._tail.next = node
            self._tail = node
        self._size += 1
        return self

    def delete(self, value: object) -> bool:
        """Remove the first matching value if present."""
        previous: _Node | None = None
        current = self._head

        while current is not None:
            if current.value == value:
                if previous is None:
                    self._head = current.next
                else:
                    previous.next = current.next
                if current is self._tail:
                    self._tail = previous
                self._size -= 1
                return True
            previous = current
            current = current.next

        return False

    def search(self, value: object) -> bool:
        """Return True when value exists, otherwise False."""
        current = self._head
        while current is not None:
            if current.value == value:
                return True
            current = current.next
        return False

    def reverse(self) -> LinkedList:
        """Reverse the list in place."""
        previous: _Node | None = None
        current = self._head
        self._tail = self._head

        while current is not None:
            next_node = current.next
            current.next = previous
            previous = current
            current = next_node

        self._head = previous
        return self

    def __iter__(self) -> Iterator[object]:
        current = self._head
        while current is not None:
            yield current.value
            current = current.next

    def __len__(self) -> int:
        return self._size

    def to_list(self) -> list[object]:
        return list(self)

    def __repr__(self) -> str:
        return f"LinkedList({self.to_list()!r})"
