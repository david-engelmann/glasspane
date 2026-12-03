"""Demo bug #11: shallow copy when a deep copy is needed.

`snapshot(state)` should return a deep copy so mutations to the
snapshot don't affect the original state. The buggy implementation
uses `dict.copy()` (a shallow copy), so nested lists are still
shared with the original.

Run normally:
  $ python examples/buggy_shallow_copy.py
  RuntimeError: original.tags mutated through snapshot; got ['alpha', 'beta', 'new']
"""

from __future__ import annotations


def snapshot(state: dict) -> dict:
    """Return an independent copy of `state` that won't share nested mutables."""
    # BUG: `dict.copy()` is a shallow copy, so top-level keys are
    # duplicated but nested objects (lists, dicts) remain shared
    # references with the original.
    return state.copy()


def main() -> None:
    original = {"id": 1, "tags": ["alpha", "beta"]}
    snap = snapshot(original)
    # Mutating the snapshot's nested list should NOT touch the original.
    snap["tags"].append("new")
    if "new" in original["tags"]:
        raise RuntimeError(
            f"original.tags mutated through snapshot; got {original['tags']}"
        )
    print(f"ok: snapshot is independent; original.tags={original['tags']}")


if __name__ == "__main__":
    main()
