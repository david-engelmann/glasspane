# glasspane examples

These Python programs each demonstrate one bug. Most of them print a failure and exit 1 when run directly. `inspect_aggregation.py` is the 30-second glasspane run from the [root README](../README.md). It launches `buggy_aggregation.py` under debugpy, pauses at the sum line, and prints the locals. `inspect_lru_evict.py` steps over an overflowing cache put and prints the keys before and after. `inspect_late_binding.py` pauses after the adders are built and evaluates each one. The measured runs and wall-clock times also stand in [Inspecting a live program](../docs/inspecting-a-live-program.md).

Install the package first, from the repository root.

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

## inspect_aggregation.py

```console
$ python examples/inspect_aggregation.py
paused at examples/buggy_aggregation.py:27 (breakpoint)
filtered = []
orders = [{'id': 'A', 'value': 100}, {'id': 'B', 'value': 100}, {'id': 'C', 'value': 50}]
```

The script exits 0 after it continues the program and closes the session. The program under debug still takes the buggy path, so its own exit status is not the script's exit status.

## inspect_lru_evict.py

```console
$ python examples/inspect_lru_evict.py
paused at examples/buggy_lru_evict.py:45 (breakpoint)
cache.keys() before put('d') = ['a', 'b', 'c']
paused at examples/buggy_lru_evict.py:46 (step)
cache.keys() after put('d') = ['a', 'b', 'd']
```

The script exits 0 after it continues the program and closes the session.

## inspect_late_binding.py

```console
$ python examples/inspect_late_binding.py
paused at examples/buggy_late_binding.py:28 (breakpoint)
adders[0](10) = 12
adders[1](10) = 12
adders[2](10) = 12
```

The script prints the three evaluations, ends the debug session, and exits 0. It does not continue the fixture through the later `RuntimeError`.

## Fixtures

Each command below was run from the repository root with the same virtualenv. Tracebacks include machine-local paths, so only the stable printed lines and the process exit status are recorded here.

### buggy_aggregation.py

A filter uses `>` where `>=` was meant, so every order priced at the threshold is dropped and the total is 0.

```console
$ python examples/buggy_aggregation.py
Expected total: 200
Got: 0
```

The process exits 1.

### buggy_recursion.py

A recursive helper mutates a shared default argument, so the second tree is appended to the first result. This fixture prints the wrong result and exits 0.

```console
$ python examples/buggy_recursion.py
Expected per-tree result: [1, 2, 3] then [4, 5]
Got: [1, 2, 3] then [1, 2, 3, 4, 5]
```

### Other fixtures

These fixtures raise `RuntimeError` and exit 1. The message below is the last line of stderr from each run.

| File | What the bug is | Last line of stderr |
| --- | --- | --- |
| `buggy_async_swallow.py` | An async parser swallows `ValueError` and returns 0 | `RuntimeError: parse_amount('xyz') should raise ValueError but returned 0` |
| `buggy_context_manager.py` | `__exit__` returns `True` and swallows the exception | `RuntimeError: ValueError should have propagated but was swallowed` |
| `buggy_counter.py` | `__next__` skips the starting value | `RuntimeError: counter skipped its starting value (got 1, expected 0)` |
| `buggy_default_arg.py` | A mutable default list leaks events across calls | `RuntimeError: second call should start with empty log; got 2 events` |
| `buggy_floor_division.py` | `/` is used where floor division is required | `RuntimeError: page_count(7, 3) should be 3; got 2.3333333333333335` |
| `buggy_late_binding.py` | A loop closure captures the loop variable by reference | `RuntimeError: lambdas[0](10) should be 10; got 12 (all lambdas captured the last i)` |
| `buggy_lru_evict.py` | The cache evicts the newest key instead of the oldest | `RuntimeError: oldest key 'a' should be evicted; cache keys: ['a', 'b', 'd']` |
| `buggy_replace_first.py` | `str.replace` is capped at one substitution | `RuntimeError: only first occurrence replaced; got 'X b a c a'` |
| `buggy_shallow_copy.py` | `dict.copy()` shares a nested list with the original | `RuntimeError: original.tags mutated through snapshot; got ['alpha', 'beta', 'new']` |
| `buggy_sort_key.py` | The sort key uses `name` instead of `priority` | `RuntimeError: items not sorted by priority; got ['alpha', 'mike', 'zulu']` |
| `buggy_state_machine.py` | A missing transition never reaches `done` | `RuntimeError: state machine did not reach \`done\` after 16 events` |
| `buggy_strip_whitespace.py` | `str.strip(chars)` treats the argument as a character set | `RuntimeError: clean_label('  hello world  ') should be 'hello world'; got 'world'` |

The table above is the captured output.
