"""Demo bug #1: an off-by-one filter that empties the input before aggregation.

Run from a debug session:
  - debug_launch with this file's path and stop_on_entry=True
  - debug_set_breakpoint at line 26 (the `total = sum(o["value"] for o in filtered)` line)
  - debug_continue, then debug_wait_for_stop
  - when paused, debug_evaluate("filtered") and debug_evaluate("orders")
  - the agent should notice `filtered` is empty even though `orders` is not,
    then look at the filter predicate on line 25

Run normally to see the bug surface as wrong output:
  $ python examples/buggy_aggregation.py
  Expected total: 200
  Got: 0
"""

from __future__ import annotations


def aggregate_qualified_orders(orders: list[dict]) -> int:
    """Sum the value of orders priced *strictly above* a threshold."""
    threshold = 100
    # BUG: filter excludes orders priced exactly at the threshold;
    # the test data uses orders priced at 100, so everything is dropped.
    filtered = [o for o in orders if o["value"] > threshold]
    total = sum(o["value"] for o in filtered)
    return total


def main() -> None:
    orders = [
        {"id": "A", "value": 100},
        {"id": "B", "value": 100},
        {"id": "C", "value": 50},
    ]
    expected = sum(o["value"] for o in orders if o["value"] >= 100)
    got = aggregate_qualified_orders(orders)
    print(f"Expected total: {expected}")
    print(f"Got: {got}")
    if got != expected:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
