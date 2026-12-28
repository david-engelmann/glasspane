// Demo bug #6 (Rust / lldb-dap): loop stops one element early and drops the last order.
//
// Compile with debug symbols and no optimizations:
//   rustc -g -C opt-level=0 examples/buggy_total.rs -o /tmp/buggy_total_rs
//
// Run normally:
//   /tmp/buggy_total_rs
//   Expected total: 250
//   Got: 200
//
// Debug with glasspane (adapter="auto" detects Mach-O/ELF -> lldb-dap):
//   - debug_launch("/tmp/buggy_total_rs", breakpoints=[{"file": ".../examples/buggy_total.rs", "line": 23}], wait_for_stop=True, include_snapshot=True)

fn sum_orders(orders: &[i32]) -> i32 {
    let mut total = 0;
    // BUG: stops at `orders.len() - 1`, skipping the final order (50).
    for i in 0..(orders.len() - 1) {
        total += orders[i];
    }
    total
}

fn main() {
    let orders = vec![100, 100, 50];
    let got = sum_orders(&orders);
    let count = orders.len();
    println!("Expected total: 250");
    println!("Got: {} (from {} orders)", got, count);
    if got != 250 {
        std::process::exit(1);
    }
}
