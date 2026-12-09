from binary_search_tree import BinarySearchTree


def main() -> None:
    tree = BinarySearchTree()
    assert tree.root is None

    tree.insert(5)
    assert tree.root is not None
    assert tree.search(5)
    assert not tree.search(7)
    assert tree.in_order_traversal() == [5]

    for value in [3, 7, 2, 4, 6, 8, 7, 3, 5]:
        tree.insert(value)

    assert tree.search(4)
    assert not tree.search(9)
    assert tree.in_order_traversal() == [2, 3, 3, 4, 5, 5, 6, 7, 7, 8]


if __name__ == "__main__":
    main()
    print("verification passed")
