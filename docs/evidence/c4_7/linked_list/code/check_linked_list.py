from linked_list import LinkedList

ll = LinkedList()
assert ll.search(10) is False

ll.insert(1)
ll.insert(2)
ll.insert(3)

values = []
current = ll._head
while current is not None:
    values.append(current.value)
    current = current.next

assert values == [1, 2, 3]
assert ll.search(2) is True
assert ll.search(99) is False

print('ok')
