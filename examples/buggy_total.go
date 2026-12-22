// Demo bug #5 (Go / delve): loop stops one element early and drops the last order.
//
// Run normally:
//
//	go run examples/buggy_total.go
//	Expected total: 250
//	Got: 200
//
// Compile with debug info disabled optimizations:
//
//	go build -gcflags="all=-N -l" -o /tmp/buggy_total examples/buggy_total.go
//
// Debug with glasspane (adapter="delve"):
//   - debug_launch("/tmp/buggy_total", adapter="delve", stop_on_entry=True)
//   - debug_set_breakpoint(".../examples/buggy_total.go", line=28)
//   - debug_continue, then debug_wait_for_stop
//   - debug_evaluate("total") -> 200, debug_evaluate("len(orders)") -> 3
package main

import "fmt"

func sumOrders(orders []int) int {
	total := 0
	// BUG: stops at len(orders)-1, dropping the last order (50).
	for i := 0; i < len(orders)-1; i++ {
		total += orders[i]
	}
	return total
}

func main() {
	orders := []int{100, 100, 50}
	got := sumOrders(orders)
	fmt.Println("Expected total: 250")
	fmt.Printf("Got: %d\n", got)
}
