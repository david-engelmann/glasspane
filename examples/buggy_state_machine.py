"""Demo bug #3: a state machine that never reaches the terminal state.

Run from a debug session:
  - debug_launch with this file's path and stop_on_entry=True
  - debug_set_breakpoint at line 33 (the `transitions[state]` lookup)
  - debug_continue, then debug_wait_for_stop
  - on each pause, debug_evaluate("state") and debug_evaluate("event")
  - watch `state` cycle without ever reaching `done` — the agent should notice
    the missing transition out of `processing` on the `complete` event.

Run normally:
  $ python examples/buggy_state_machine.py
  RuntimeError: state machine did not reach `done` after 16 events
"""

from __future__ import annotations


# BUG: the `processing` state has no `complete` → `done` transition wired up.
# The state machine cycles between `idle` and `processing` forever.
TRANSITIONS = {
    "idle": {"start": "processing"},
    "processing": {
        "tick": "processing",
        "fail": "idle",
        # missing: "complete": "done"
    },
    "done": {},
}


def step(state: str, event: str) -> str:
    transitions = TRANSITIONS
    return transitions[state].get(event, state)


def run(events: list[str]) -> str:
    state = "idle"
    for ev in events:
        state = step(state, ev)
        if state == "done":
            return state
    raise RuntimeError(f"state machine did not reach `done` after {len(events)} events")


def main() -> None:
    print(run(["start", "tick", "tick", "complete"] * 4))


if __name__ == "__main__":
    main()
