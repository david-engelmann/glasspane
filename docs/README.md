# glasspane docs

This index describes the tools and resources the server exposes, how to point an MCP client at it, and how to run the tests. The first run with captured output stands in the [root README](../README.md). [Inspecting a live program](inspecting-a-live-program.md) is a short talking point that states the problem, why a debugger session matters for an MCP client, how `DebugSession` works, and measured inspect runs with captured output. The [examples index](../examples/README.md) lists the fixtures and the inspect scripts.

## Layout

```
Agent (MCP over stdio)
    <->  glasspane (FastMCP server and DebugSession)
    <->  DAP
    <->  debugpy (Python program under test)
```

`glasspane/server.py` wires each MCP tool to a method on `DebugSession`. `glasspane/session.py` runs the DAP handshake and keeps session state for the resource layer. `glasspane/dap_client.py` speaks DAP JSON-RPC over asyncio streams. `glasspane/adapters/debugpy_adapter.py` is the only adapter shipped in this tree.

The adapter interface is language-agnostic. Later adapters for other debuggers would live under `glasspane/adapters/` and would not have to change the tool names.

## Tools

| Tool | DAP request | Purpose |
| --- | --- | --- |
| `debug_launch(program, args, cwd, env)` | `launch` or `attach`, chosen by the adapter | Start a Python program under debugpy |
| `debug_set_breakpoint(file, line, condition?)` | `setBreakpoints` | Place a breakpoint, optionally with a condition |
| `debug_list_breakpoints()` | (cached on the session) | All breakpoints set this session |
| `debug_continue()` | `continue` | Resume execution |
| `debug_step_over()` | `next` | Step over the current line |
| `debug_step_in()` | `stepIn` | Step into a call |
| `debug_step_out()` | `stepOut` | Step out of the current function |
| `debug_pause()` | `pause` | Pause a running program |
| `debug_evaluate(expression, frame_id?)` | `evaluate` | Evaluate an expression in scope |
| `debug_stack_trace(thread_id?)` | `stackTrace` | Call stack of the paused thread |
| `debug_scopes(frame_id)` | `scopes` | Locals, globals, and closure for a frame |
| `debug_variables(variables_reference)` | `variables` | Expand a variable reference |
| `debug_threads()` | `threads` | List running threads |
| `debug_terminate()` | `disconnect` | End the debug session |

This tree holds one debug session at a time.

## Resources

| Resource | Contents |
| --- | --- |
| `debug://session-state` | `running`, `paused`, or `terminated`, plus `stopped` info |
| `debug://breakpoints` | All breakpoints, grouped by source |
| `debug://output/stdout` | Captured program stdout |
| `debug://output/stderr` | Captured program stderr |

## Stdio server

The MCP server speaks MCP over stdio.

```sh
python -m glasspane.server
```

A client config entry looks like this, with the `command` path pointing at the virtualenv interpreter in your clone.

```json
{
  "glasspane": {
    "command": "/path/to/glasspane/.venv/bin/python",
    "args": ["-m", "glasspane.server"]
  }
}
```

`glasspane/server.py` imports `FastMCP` from `mcp.server.fastmcp`. That module path exists in mcp 1.x. A bare `pip install -e '.[dev]'` can resolve mcp 2.x, and mcp 2.x renamed that class, so `python -m glasspane.server` fails until the import is updated or an mcp 1.x wheel is installed. The inspect script in the first run does not import the server module, and the tests in `tests/` do not import it either.

## Tests

From a virtualenv with the development extras installed

```sh
pytest
```

runs the unit tests and the debugpy integration test. The unit tests stub the DAP transport with in-memory streams. The integration test spawns a real debugpy subprocess, pauses on `examples/buggy_aggregation.py`, evaluates `filtered` and `orders`, and checks the empty-filter result.

To run only the unit tests

```sh
pytest -k 'not integration'
```

## Current state

This tree ships a Python debugpy adapter only. Multi-language adapters are designed for but not shipped. Attach to an already running process is not supported. One debug session at a time.
