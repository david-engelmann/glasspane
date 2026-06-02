"""Demo bug #6: async function that silently swallows ValueError.

`parse_amount(raw)` should re-raise on bad input but its `except`
clause is too broad and returns `0` instead. Test data: an invalid
input returns 0 when it should raise.

Run normally:
  $ python examples/buggy_async_swallow.py
  RuntimeError: parse_amount('xyz') should raise ValueError but returned 0
"""

from __future__ import annotations

import asyncio


async def parse_amount(raw: str) -> int:
    """Parse a string into an int. Should raise ValueError on bad input."""
    try:
        return int(raw)
    # BUG: swallowing ALL exceptions silently masks the real problem.
    # The caller has no way to distinguish a successful parse-to-zero
    # from a parse failure.
    except Exception:
        return 0


async def amain() -> None:
    # Good input → 42.
    good = await parse_amount("42")
    assert good == 42, f"good case should be 42, got {good}"
    # Bad input should raise, but the buggy version returns 0.
    try:
        bad = await parse_amount("xyz")
    except ValueError:
        print("ok: bad input correctly raised ValueError")
        return
    raise RuntimeError(
        f"parse_amount('xyz') should raise ValueError but returned {bad}"
    )


def main() -> None:
    asyncio.run(amain())


if __name__ == "__main__":
    main()
