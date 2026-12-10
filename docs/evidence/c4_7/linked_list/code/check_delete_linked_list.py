from linked_list import LinkedList


def values(lst):
    out = []
    current = lst._head
    while current is not None:
        out.append(current.value)
        current = current.next
    return out


# duplicate deletion removes only first match
lst = LinkedList()
for v in [1, 2, 3, 2, 4]:
    lst.insert(v)
lst.delete(2)
assert values(lst) == [1, 3, 2, 4]

# missing value leaves list unchanged
before = values(lst)
lst.delete(99)
assert values(lst) == before

# empty list delete is safe
empty = LinkedList()
empty.delete(123)
assert values(empty) == []

print('ok')
