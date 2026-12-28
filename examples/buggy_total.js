// Demo bug #8 (JavaScript / Node.js): loop stops one element early and drops the last order.
//
// Run normally:
//   node examples/buggy_total.js
//   Expected total: 250
//   Got: 200

function sumOrders(orders) {
  let total = 0;
  // BUG: stops at `orders.length - 1`, skipping the final order (50).
  for (let i = 0; i < orders.length - 1; i++) {
    total += orders[i];
  }
  return total;
}

const orders = [100, 100, 50];
const got = sumOrders(orders);
console.log("Expected total: 250");
console.log(`Got: ${got}`);
process.exitCode = got === 250 ? 0 : 1;
