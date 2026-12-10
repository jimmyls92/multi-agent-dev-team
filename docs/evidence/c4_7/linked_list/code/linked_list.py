class _Node:
    """Private node for a singly linked list."""

    __slots__ = ("value", "next")

    def __init__(self, value, next=None):
        self.value = value
        self.next = next


class LinkedList:
    """A simple singly linked list."""

    def __init__(self) -> None:
        self._head = None
        self._tail = None

    @property
    def head(self) -> _Node | None:
        return self._head

    def insert(self, value: object) -> None:
        """Append value to the end of the list."""
        new_node = _Node(value)
        if self._head is None:
            self._head = self._tail = new_node
        else:
            self._tail.next = new_node
            self._tail = new_node

    def delete(self, value: object) -> None:
        """Remove the first node whose value matches the given value."""
        current = self._head
        previous = None

        while current is not None:
            if current.value == value:
                if previous is None:
                    self._head = current.next
                else:
                    previous.next = current.next
                if current is self._tail:
                    self._tail = previous
                return
            previous = current
            current = current.next

    def reverse(self) -> None:
        """Reverse the linked list in place."""
        previous = None
        current = self._head
        self._tail = self._head

        while current is not None:
            nxt = current.next
            current.next = previous
            previous = current
            current = nxt

        self._head = previous

    def search(self, value: object) -> bool:
        """Return True if value is present, otherwise False."""
        current = self._head
        while current is not None:
            if current.value == value:
                return True
            current = current.next
        return False
