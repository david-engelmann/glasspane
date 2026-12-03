"""Demo bug #14: `str.strip(chars)` misuse that strips wrong characters.

`clean_label(raw)` should strip leading/trailing WHITESPACE from a
label string. The buggy implementation passes a string argument to
`strip()` interpreting it as a SET OF CHARACTERS to strip, which
includes ASCII letters in the cleanup set.

Run normally:
  $ python examples/buggy_strip_whitespace.py
  RuntimeError: clean_label('  hello world  ') should be 'hello world'; got 'world'
"""

from __future__ import annotations


def clean_label(raw: str) -> str:
    """Strip leading + trailing whitespace from `raw`."""
    # BUG: passing a string as an argument to `strip()` treats each
    # character in that string as a member of a set to strip. Here
    # we accidentally pass " helo" which strips spaces AND every
    # h/e/l/o character from the ends.
    return raw.strip(" helo")


def main() -> None:
    result = clean_label("  hello world  ")
    expected = "hello world"
    if result != expected:
        raise RuntimeError(
            f"clean_label('  hello world  ') should be '{expected}'; "
            f"got '{result}'"
        )
    print(f"ok: clean_label -> '{result}'")


if __name__ == "__main__":
    main()
