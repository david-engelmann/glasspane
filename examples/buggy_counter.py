"""Demo bug #4: an iterator class whose `__next__` is off-by-one.

`Counter(start)` should yield `start, start+1, start+2, ...` but the
buggy implementation skips the starting value and yields
`start+1, start+2, ...`. Test data: list(Counter(0))[:3] should equal
[0, 1, 2] but the bug makes it [1, 2, 3].

Run normally:
  $ python examples/buggy_counter.py
  RuntimeError: counter skipped its starting value (got 1, expected 0)
"""

from __future__ import annotations


class Counter:
    """Yield consecutive integers starting from `start`."""

    def __init__(self, start: int = 0) -> None:
        # BUG: stash the next-to-yield value, but increment BEFORE
        # yielding instead of after — so the start value is never
        # returned.
        self._n = start

    def __iter__(self) -> "Counter":
        return self

    def __next__(self) -> int:
        self._n += 1
        return self._n - 0  # off-by-one: should return then increment


def main() -> None:
    c = Counter(0)
    first = next(c)
    if first != 0:
        raise RuntimeError(
            f"counter skipped its starting value (got {first}, expected 0)"
        )
    print("ok: Counter starts at 0")


if __name__ == "__main__":
    main()
