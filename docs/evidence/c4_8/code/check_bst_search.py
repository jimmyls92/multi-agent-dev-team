from binary_search_tree import BinarySearchTree


class Unorderable:
    def __lt__(self, other):
        raise TypeError("cannot compare")

    def __gt__(self, other):
        raise TypeError("cannot compare")


def main() -> None:
    bst = BinarySearchTree()
    for value in [10, 4, 15]:
        bst.insert(value)

    assert bst.search(4) is True
    assert bst.search(99) is False

    empty = BinarySearchTree()
    assert empty.search("missing") is False

    try:
        bst.insert(None)
    except TypeError:
        pass
    else:
        raise AssertionError("insert(None) should raise TypeError")

    try:
        bst.search(None)
    except TypeError:
        pass
    else:
        raise AssertionError("search(None) should raise TypeError")

    try:
        bst.insert(Unorderable())
    except TypeError:
        pass
    else:
        raise AssertionError("insert(Unorderable()) should raise TypeError")

    try:
        bst.search(Unorderable())
    except TypeError:
        pass
    else:
        raise AssertionError("search(Unorderable()) should raise TypeError")

    print("BST search checks passed")


if __name__ == "__main__":
    main()
