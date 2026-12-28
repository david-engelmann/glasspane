# Example Fixtures

Self-contained buggy programs for testing and demonstrating `glasspane` across
Python, JavaScript, TypeScript, C, C++, Go, and Rust.

## Python (`adapter="debugpy"`)

| Fixture | Bug pattern |
|---|---|
| [`buggy_aggregation.py`](buggy_aggregation.py) | Off-by-one filter (`>` vs `>=`) drops orders equal to threshold |
| [`buggy_async_swallow.py`](buggy_async_swallow.py) | Async function silently catches and swallows exceptions |
| [`buggy_context_manager.py`](buggy_context_manager.py) | `__exit__` returns `True`, hiding exceptions |
| [`buggy_counter.py`](buggy_counter.py) | Iterator `__next__` off-by-one |
| [`buggy_default_arg.py`](buggy_default_arg.py) | Mutable default argument leaks state across calls |
| [`buggy_floor_division.py`](buggy_floor_division.py) | `/` used instead of `//` for integer counts |
| [`buggy_late_binding.py`](buggy_late_binding.py) | Lambda inside loop captures loop variable by reference |
| [`buggy_lru_evict.py`](buggy_lru_evict.py) | LRU cache evicts newest entry instead of oldest |
| [`buggy_recursion.py`](buggy_recursion.py) | Recursive helper mutates a shared default list |
| [`buggy_replace_first.py`](buggy_replace_first.py) | `str.replace(..., 1)` only replaces first occurrence |
| [`buggy_shallow_copy.py`](buggy_shallow_copy.py) | `dict.copy()` used where deep copy is required |
| [`buggy_sort_key.py`](buggy_sort_key.py) | Wrong `key=` passed to `sorted()` |
| [`buggy_state_machine.py`](buggy_state_machine.py) | Missing `complete` → `done` transition out of `processing` |
| [`buggy_strip_whitespace.py`](buggy_strip_whitespace.py) | `str.strip(chars)` removes characters instead of whitespace |

## JavaScript & TypeScript (`adapter="node"`)

| Fixture | Bug pattern |
|---|---|
| [`buggy_total.js`](buggy_total.js) | Loop stops at `orders.length - 1`, skipping the final order |
| [`buggy_total.ts`](buggy_total.ts) | Strict `>` filter drops orders equal to threshold (Node >= 22.6) |

## C & C++ (`adapter="lldb-dap"`)

| Fixture | Bug pattern |
|---|---|
| [`buggy_total.c`](buggy_total.c) | Loop stops at `count - 1`, skipping the final order (compile with `cc -g -O0`) |
| [`buggy_total.cpp`](buggy_total.cpp) | Loop stops at `orders.size() - 1`, skipping the final order (compile with `clang++ -std=c++17 -g -O0`) |

## Go (`adapter="delve"`)

| Fixture | Bug pattern |
|---|---|
| [`buggy_total.go`](buggy_total.go) | Loop stops at `len(orders)-1`, skipping the final order (compile with `go build -gcflags="all=-N -l"`) |

## Rust (`adapter="lldb-dap"`)

| Fixture | Bug pattern |
|---|---|
| [`buggy_total.rs`](buggy_total.rs) | Loop stops at `orders.len() - 1`, skipping the final order (compile with `rustc -g -C opt-level=0`) |
