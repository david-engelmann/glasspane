# glasspane

glasspane is a Model Context Protocol server that exposes Debug Adapter Protocol operations as tools so an MCP client can launch a program under a debugger, set breakpoints, step, and evaluate expressions in the current scope.

## Run it in 30 seconds

From a clone, create a virtualenv and install the package with its development extras.

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

The examples directory ships a Python program that reports the wrong total because a filter uses `>` where `>=` was meant. Running it without a debugger shows the wrong result.

```console
$ python examples/buggy_aggregation.py
Expected total: 200
Got: 0
```

The inspect script starts that same program under debugpy, pauses at the line that sums the filtered orders, and prints the locals.

```console
$ python examples/inspect_aggregation.py
paused at examples/buggy_aggregation.py:27 (breakpoint)
filtered = []
orders = [{'id': 'A', 'value': 100}, {'id': 'B', 'value': 100}, {'id': 'C', 'value': 50}]
```

`filtered` is empty even though `orders` holds three items. The predicate on line 26 keeps only values strictly above 100, and every qualifying order in the fixture is priced at 100.

The [examples index](examples/README.md) lists the other bug fixtures and how each one fails when run directly.

To point an MCP client at the stdio server, run `python -m glasspane.server`. A sample client entry and the current import constraint are in the [docs index](docs/README.md).

## What it covers and what it does not

| glasspane does | glasspane does not |
| --- | --- |
| Speak MCP over stdio and map each tool to one DAP request | Debug a language other than Python in this tree (only the debugpy adapter is shipped) |
| Launch a Python program under debugpy, set breakpoints, step, pause, and evaluate expressions | Attach to a process that is already running |
| Expose session state, breakpoints, and captured stdout and stderr as MCP resources | Run more than one debug session at a time |
| Keep later language adapters behind the Adapter interface | Ship lldb, JavaScript, Go, or JDB adapters |

The inspect script and the `DebugSession` API use debugpy directly. They do not import the stdio server module.

## Related tools

These tools each cover a different part of an agent run.

| Tool | What it covers |
| --- | --- |
| [paperproof](https://github.com/david-engelmann/paperproof) | Recomputes the claims in an agent's work report from the evidence the report cites |
| [flighttape](https://github.com/david-engelmann/flighttape) | Records every agent run as one tape of events, tool calls, diffs, spend, timings, and outcome |
| [recognitio](https://github.com/david-engelmann/recognitio) | Pulls a pull request or commit range into one verified review packet |

## Documentation

The [docs index](docs/README.md) describes the tools, the resources, the stdio server, and how to run the tests. [Inspecting a live program](docs/inspecting-a-live-program.md) walks through the problem, the mechanism, and measured inspect runs. The [examples index](examples/README.md) lists every fixture and the inspect scripts.

## License

MIT. See [LICENSE](LICENSE).
