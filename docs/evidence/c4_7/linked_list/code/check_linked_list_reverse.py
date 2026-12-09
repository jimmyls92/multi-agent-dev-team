from linked_list import LinkedList

# Empty list reverse.
empty = LinkedList()
empty.reverse()
assert empty.to_list() == []
assert len(empty) == 0

# Single-node reverse.
single = LinkedList()
single.insert(42)
single.reverse()
assert single.to_list() == [42]
assert len(single) == 1

# Multi-node reverse.
multiple = LinkedList()
for value in [1, 2, 3, 4]:
    multiple.insert(value)
multiple.reverse()
assert multiple.to_list() == [4, 3, 2, 1], multiple.to_list()

# Mixed operations preserve structure.
mixed = LinkedList()
for value in [1, 2, 2, 3, 4]:
    mixed.insert(value)
assert mixed.delete(2) is True
assert mixed.search(4) is True
assert mixed.search(99) is False
mixed.reverse()
assert mixed.to_list() == [4, 3, 2, 1], mixed.to_list()

# Subsequent operations still work after reverse.
mixed.insert(5)
assert mixed.to_list() == [4, 3, 2, 1, 5], mixed.to_list()
assert mixed.delete(4) is True
assert mixed.to_list() == [3, 2, 1, 5], mixed.to_list()
assert mixed.search(5) is True

print('ok')
