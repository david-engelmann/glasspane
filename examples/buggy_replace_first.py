"""Demo bug #9: function replaces ONLY the first occurrence instead of all.

`replace_all(s, old, new)` should replace every occurrence of `old`
with `new`. The buggy implementation uses `str.replace(old, new, 1)`
which stops after the first match.

Run normally:
  $ python examples/buggy_replace_first.py
  RuntimeError: only first occurrence replaced; got 'X b a c a'
"""

from __future__ import annotations


def replace_all(s: str, old: str, new: str) -> str:
    """Replace EVERY occurrence of `old` in `s` with `new`."""
    # BUG: the 3rd argument to `replace` caps the number of
    # replacements. We don't want a cap.
    return s.replace(old, new, 1)


def main() -> None:
    result = replace_all("a b a c a", "a", "X")
    expected = "X b X c X"
    if result != expected:
        raise RuntimeError(
            f"only first occurrence replaced; got '{result}'"
        )
    print(f"ok: replaced all -> '{result}'")


if __name__ == "__main__":
    main()
