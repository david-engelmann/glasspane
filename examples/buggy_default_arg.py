"""Demo bug #5: mutable default argument poisoning.

`record_event(name, log=[])` uses a list literal as the default value
for `log`. Subsequent calls without an explicit `log=` keep mutating
the same shared list, so events accumulate across calls.

Run normally:
  $ python examples/buggy_default_arg.py
  RuntimeError: second call should start with empty log; got 2 events
"""

from __future__ import annotations


# BUG: `log=[]` is evaluated once at function-definition time.
# Subsequent calls without an explicit `log=` keep mutating the
# same shared list.
def record_event(name: str, log: list[str] = []) -> list[str]:
    log.append(name)
    return log


def main() -> None:
    first = record_event("alpha")
    if len(first) != 1:
        raise RuntimeError(f"first call should have 1 event; got {len(first)}")
    # A fresh call should produce a fresh log.
    second = record_event("beta")
    if len(second) != 1:
        raise RuntimeError(
            f"second call should start with empty log; got {len(second)} events"
        )
    print(f"ok: each call gets a fresh log; first={first}, second={second}")


if __name__ == "__main__":
    main()
