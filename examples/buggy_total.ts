// Demo bug #9 (TypeScript / Node.js >= 22.6): off-by-one filter drops orders equal to threshold.
//
// Run normally (Node >= 22.6):
//   node --experimental-strip-types examples/buggy_total.ts
//   Expected total: 200
//   Got: 0

interface Order {
  id: string;
  value: number;
}

function aggregateQualified(orders: Order[], threshold = 100): number {
  // BUG: strict `>` drops orders equal to threshold (should be `>=`).
  const filtered = orders.filter((o) => o.value > threshold);
  let total = 0;
  for (const order of filtered) {
    total += order.value;
  }
  return total;
}

const orders: Order[] = [
  { id: "A", value: 100 },
  { id: "B", value: 100 },
  { id: "C", value: 50 },
];
const got = aggregateQualified(orders);
console.log("Expected total: 200");
console.log(`Got: ${got}`);
process.exitCode = got === 200 ? 0 : 1;
