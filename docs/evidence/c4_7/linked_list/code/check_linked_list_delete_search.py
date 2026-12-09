from linked_list import LinkedList

# Duplicate delete removes only the first match.
ll = LinkedList()
for value in [1, 2, 2, 3]:
    ll.insert(value)
assert ll.delete(2) is True
assert ll.to_list() == [1, 2, 3], ll.to_list()

# Deleting a missing value leaves the list unchanged.
ll2 = LinkedList()
for value in [4, 5, 6]:
    ll2.insert(value)
assert ll2.delete(7) is False
assert ll2.to_list() == [4, 5, 6], ll2.to_list()

# Search truthiness / falsiness.
assert ll2.search(5)
assert not ll2.search(99)

print('ok')
