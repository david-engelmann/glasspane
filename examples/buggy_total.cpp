// Demo bug #7 (C++ / lldb-dap): loop stops one element early and drops the last order.
//
// Compile with debug symbols and no optimizations:
//   clang++ -std=c++17 -g -O0 examples/buggy_total.cpp -o /tmp/buggy_total_cpp
//
// Run normally:
//   /tmp/buggy_total_cpp
//   Expected total: 250
//   Got: 200

#include <iostream>
#include <vector>

static int sum_orders(const std::vector<int>& orders) {
    int total = 0;
    // BUG: stops at `orders.size() - 1`, skipping the final order (50).
    for (std::size_t i = 0; i + 1 < orders.size(); ++i) {
        total += orders[i];
    }
    return total;
}

int main() {
    std::vector<int> orders = {100, 100, 50};
    int got = sum_orders(orders);
    std::cout << "Expected total: 250\n";
    std::cout << "Got: " << got << "\n";
    return got == 250 ? 0 : 1;
}
