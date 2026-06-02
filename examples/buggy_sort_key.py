"""Demo bug #7: wrong `key=` argument for sort over dicts.

`sort_by_priority(items)` should sort by the `"priority"` field
(ascending) but uses `key=lambda x: x["name"]` instead — sorting
alphabetically by name. Test data verifies the priority order.

Run normally:
  $ python examples/buggy_sort_key.py
  RuntimeError: items not sorted by priority; got ['zulu', 'alpha', 'mike']
"""

from __future__ import annotations


def sort_by_priority(items: list[dict]) -> list[dict]:
    """Sort items ascending by priority (lower = higher precedence)."""
    # BUG: sorting by name instead of priority.
    return sorted(items, key=lambda x: x["name"])


def main() -> None:
    items = [
        {"name": "alpha", "priority": 5},
        {"name": "mike", "priority": 10},
        {"name": "zulu", "priority": 1},
    ]
    sorted_items = sort_by_priority(items)
    got_priorities = [it["priority"] for it in sorted_items]
    if got_priorities != [1, 5, 10]:
        names = [it["name"] for it in sorted_items]
        raise RuntimeError(f"items not sorted by priority; got {names}")
    print("ok: sorted by priority")


if __name__ == "__main__":
    main()
