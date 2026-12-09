from binary_search_tree import BinarySearchTree


def main() -> None:
    bst = BinarySearchTree()
    assert bst.in_order_traversal() == []

    for value in [5, 2, 8, 1, 3]:
        bst.insert(value)
    assert bst.in_order_traversal() == [1, 2, 3, 5, 8]

    for value in [3, 5, 5, 1, 8]:
        bst.insert(value)
    assert bst.in_order_traversal() == [1, 2, 3, 5, 8]

    print("BST checks passed")


if __name__ == "__main__":
    main()
