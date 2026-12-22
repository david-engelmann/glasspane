"""Demo bug #2: a recursive helper that mutates a shared default argument.

Run from a debug session:
  - debug_launch with this file's path and stop_on_entry=True
  - debug_set_breakpoint at line 22 (`acc.append(node["value"])`)
  - debug_continue, then debug_wait_for_stop
  - on each pause, inspect `acc` via debug_evaluate("acc") or debug_scopes +
    debug_variables. After entering `flatten(tree_b)`, `acc` carries values from
    the previous call — the smoking gun for the mutable-default bug.

Run normally:
  $ python examples/buggy_recursion.py
  Expected per-tree result: [1, 2, 3] then [4, 5]
  Got: [1, 2, 3] then [1, 2, 3, 4, 5]
"""

from __future__ import annotations


# BUG: `acc=[]` is evaluated once at function-definition time. Subsequent calls
# without an explicit `acc=` keep mutating the same list.
def flatten(node: dict, acc: list[int] = []) -> list[int]:
    acc.append(node["value"])
    for child in node.get("children", []):
        flatten(child, acc)
    return acc


def main() -> None:
    tree_a = {"value": 1, "children": [{"value": 2}, {"value": 3}]}
    tree_b = {"value": 4, "children": [{"value": 5}]}
    print(f"Expected per-tree result: [1, 2, 3] then [4, 5]")
    print(f"Got: {flatten(tree_a)} then {flatten(tree_b)}")


if __name__ == "__main__":
    main()
