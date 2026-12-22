/* Demo bug #4 (C / lldb-dap): off-by-one loop drops the last order.
 *
 * Compile with debug symbols:
 *   cc -g -O0 examples/buggy_total.c -o /tmp/buggy_total
 *
 * Run normally:
 *   /tmp/buggy_total
 *   Expected total: 250
 *   Got: 200
 *
 * Debug with glasspane (adapter="lldb-dap"):
 *   - debug_launch("/tmp/buggy_total", adapter="lldb-dap", stop_on_entry=True)
 *   - debug_set_breakpoint at line 26 (`return total;`)
 *   - debug_continue, then debug_wait_for_stop
 *   - debug_evaluate("total") -> 200, debug_evaluate("count") -> 3
 */

#include <stdio.h>

static int sum_orders(const int *values, int count) {
    int total = 0;
    /* BUG: stops at `count - 1`, skipping the final order (50). */
    for (int i = 0; i < count - 1; i++) {
        total += values[i];
    }
    return total;
}

int main(void) {
    int orders[] = {100, 100, 50};
    int count = (int)(sizeof(orders) / sizeof(orders[0]));
    int got = sum_orders(orders, count);
    printf("Expected total: 250\n");
    printf("Got: %d\n", got);
    return got == 250 ? 0 : 1;
}
