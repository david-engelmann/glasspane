# Inspecting a live Python program

This page is a short talking point for glasspane. It states the problem a debugger session solves, why that matters for an MCP client, how `DebugSession` works in this tree, and the results of inspect runs measured on this machine.

## Problem

A failing program often prints only the wrong result. Running the aggregation fixture without a debugger shows the symptom and nothing about the locals that produced it.

```console
$ python examples/buggy_aggregation.py
Expected total: 200
Got: 0
```

The process exits 1. The printed total does not show why every order was dropped. That reason lives in the locals at the line that computed the sum.

The other fixtures fail the same way when run directly. The late-binding fixture raises `RuntimeError: lambdas[0](10) should be 10; got 12 (all lambdas captured the last i)` and exits 1. The LRU fixture raises `RuntimeError: oldest key 'a' should be evicted; cache keys: ['a', 'b', 'd']` and exits 1. Each message names the wrong value. None of them pause the program so a caller can inspect the values that led there.

## Why it matters now

An MCP client can already start a process and read stdout and the exit status. That is the same information a terminal already provides. To decide what went wrong, the client has to pause the program, read the current scope, and step a later line. The Debug Adapter Protocol is how a debugger talks to a runtime. glasspane maps those DAP operations to methods on `DebugSession`. The stdio server would expose the same methods as MCP tools.

## Mechanism

`DebugSession` starts the program under debugpy, sets a breakpoint, waits until the session is paused, and evaluates expressions in the top stack frame. `step_over` runs the current line and pauses again. The inspect scripts in `examples/` use that API directly. They do not import the stdio server module.

`python -m glasspane.server` is the stdio entry point. A bare `pip install -e '.[dev]'` can resolve mcp 2.x, and mcp 2.x renamed `FastMCP`, so that command currently fails with `ModuleNotFoundError` for `mcp.server.fastmcp`. The same import failure is present on the default branch. The inspect scripts and the tests in `tests/` do not import the server module, so the measured runs below do not depend on it.

## Measured results

Commands were run from the repository root after this install, on Python 3.12.7.

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

The install was already present on this machine when the times below were taken, so the numbers do not include `pip install`. Times are the `real` wall-clock seconds printed by `/usr/bin/time -p` around the same `python` command, for five consecutive runs. Every inspect run exited 0 and printed identical stdout across the five runs.

### Wrong filter, empty total

```console
$ python examples/inspect_aggregation.py
paused at examples/buggy_aggregation.py:27 (breakpoint)
filtered = []
orders = [{'id': 'A', 'value': 100}, {'id': 'B', 'value': 100}, {'id': 'C', 'value': 50}]
```

`filtered` is empty even though `orders` holds three items. The predicate on line 26 keeps only values strictly above 100, and every qualifying order in the fixture is priced at 100.

Five `/usr/bin/time -p python examples/inspect_aggregation.py` runs reported `real` times of 2.18 s, 1.79 s, 2.16 s, 2.72 s, and 2.56 s.

### Newest key evicted instead of oldest

```console
$ python examples/inspect_lru_evict.py
paused at examples/buggy_lru_evict.py:45 (breakpoint)
cache.keys() before put('d') = ['a', 'b', 'c']
paused at examples/buggy_lru_evict.py:46 (step)
cache.keys() after put('d') = ['a', 'b', 'd']
```

The script pauses before the overflowing `put('d')`, evaluates `cache.keys()`, steps over that one call, and evaluates the keys again. After the step, `'c'` is gone and `'a'` remains. The fixture's overflowing put evicted the newest key, not the oldest.

Five `/usr/bin/time -p python examples/inspect_lru_evict.py` runs reported `real` times of 2.19 s, 2.57 s, 2.72 s, 3.13 s, and 2.84 s.

### Every closure sees the last loop value

```console
$ python examples/inspect_late_binding.py
paused at examples/buggy_late_binding.py:28 (breakpoint)
adders[0](10) = 12
adders[1](10) = 12
adders[2](10) = 12
```

Each adder should add its own index, so the three calls would return 10, 11, and 12. All three return 12. The script then ends the debug session. It does not continue the fixture through the later `RuntimeError`.

Five `/usr/bin/time -p python examples/inspect_late_binding.py` runs reported `real` times of 1.87 s, 2.14 s, 1.74 s, 2.66 s, and 1.61 s.

### Tests

One run of the test suite on the same install reported 15 passed.

```console
$ pytest -q
...............                                                          [100%]
15 passed in 2.06s
```

pytest-asyncio also printed a pre-existing deprecation warning about `asyncio_default_fixture_loop_scope`. That warning is not new in these inspect scripts.
