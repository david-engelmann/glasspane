"""Demo bug #12: context manager `__exit__` silently swallows exceptions.

`Acquired` is a context manager that should NOT suppress exceptions
raised inside its `with` block. The buggy implementation returns
`True` from `__exit__`, which Python interprets as "exception handled,
suppress it." Test data: raising inside `with` should propagate, but
the buggy version silently absorbs it.

Run normally:
  $ python examples/buggy_context_manager.py
  RuntimeError: ValueError should have propagated but was swallowed
"""

from __future__ import annotations


class Acquired:
    """Resource-acquisition context manager. Should not suppress exceptions."""

    def __enter__(self) -> "Acquired":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        # BUG: returning True tells Python the exception was handled
        # and should be suppressed. Real resource managers usually
        # return False (or nothing) so exceptions propagate.
        return True


def main() -> None:
    swallowed_a_real_error = False
    try:
        with Acquired():
            raise ValueError("boom")
    except ValueError:
        swallowed_a_real_error = False  # propagated correctly
    else:
        swallowed_a_real_error = True

    if swallowed_a_real_error:
        raise RuntimeError(
            "ValueError should have propagated but was swallowed"
        )
    print("ok: __exit__ propagates exceptions")


if __name__ == "__main__":
    main()
