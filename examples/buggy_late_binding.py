"""Demo bug #10: classic Python late-binding closure in a list comprehension.

`make_adders(n)` should return a list of n lambdas where `lambdas[i]`
adds `i` to its argument. The buggy implementation uses `lambda x: x+i`
which captures `i` by reference, so every lambda sees the final value of
`i` after the loop completes.

Run normally:
  $ python examples/buggy_late_binding.py
  RuntimeError: lambdas[0](10) should be 10; got 12 (all lambdas captured the last i)
"""

from __future__ import annotations

from typing import Callable


def make_adders(n: int) -> list[Callable[[int], int]]:
    """Build a list of n lambdas; lambdas[i] adds i to its argument."""
    # BUG: every lambda captures `i` by reference. After the for-loop
    # finishes, every lambda sees the same final value (n-1).
    return [lambda x: x + i for i in range(n)]


def main() -> None:
    adders = make_adders(3)
    # Expected: adders[0](10) == 10, adders[1](10) == 11, adders[2](10) == 12.
    got = [adders[i](10) for i in range(3)]
    expected = [10, 11, 12]
    if got != expected:
        raise RuntimeError(
            f"lambdas[0](10) should be 10; got {got[0]} "
            "(all lambdas captured the last i)"
        )
    print(f"ok: each lambda captures its own i; results: {got}")


if __name__ == "__main__":
    main()
