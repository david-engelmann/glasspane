"""Demo bug #13: float division where integer floor division is required.

`page_count(items, page_size)` should return the number of pages
needed to fit `items` items at `page_size` per page. The buggy
implementation uses `/` (float division) when `//` (floor division)
+ ceiling logic is required; the result is the wrong type AND
underestimates the page count.

Run normally:
  $ python examples/buggy_floor_division.py
  RuntimeError: page_count(7, 3) should be 3; got 2.3333333333333335 (or 2)
"""

from __future__ import annotations


def page_count(items: int, page_size: int) -> int:
    """Return the number of pages needed to fit `items` at `page_size` per page."""
    # BUG: float division returns a float, not an integer count.
    # AND we need CEILING division (10 items / 3 per page = 4 pages),
    # not float division (3.33...).
    return items / page_size


def main() -> None:
    # 7 items, 3 per page → 3 pages (pages 1, 2 = full; page 3 = 1 item).
    got = page_count(7, 3)
    if got != 3:
        raise RuntimeError(
            f"page_count(7, 3) should be 3; got {got}"
        )
    # And the result must be an integer (not 2.333...).
    if not isinstance(got, int):
        raise RuntimeError(
            f"page_count(7, 3) should return int; got {type(got).__name__}"
        )
    print(f"ok: page_count(7, 3) = {got}")


if __name__ == "__main__":
    main()
