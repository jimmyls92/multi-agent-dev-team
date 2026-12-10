from linked_list import LinkedList


def values(lst):
    out = []
    current = lst._head
    while current is not None:
        out.append(current.value)
        current = current.next
    return out


# multiple values reverse in place
lst = LinkedList()
for v in [1, 2, 3, 4]:
    lst.insert(v)
lst.reverse()
assert values(lst) == [4, 3, 2, 1]
assert lst._tail.value == 1

# empty list stays empty
empty = LinkedList()
empty.reverse()
assert values(empty) == []
assert empty._head is None and empty._tail is None

# single element stays accessible
single = LinkedList()
single.insert(99)
single.reverse()
assert values(single) == [99]
assert single._head is single._tail

print('ok')
