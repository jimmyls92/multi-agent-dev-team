from linked_list import LinkedList

ll = LinkedList()
ll.insert(1)
ll.insert(2)
ll.insert(3)

assert list(ll) == [1, 2, 3], list(ll)
assert len(ll) == 3
assert ll.to_list() == [1, 2, 3]

print('ok')
