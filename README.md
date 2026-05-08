# glasspane

> A pane through which an AI agent can see into a running program.

A **Debug Adapter Protocol ↔ Model Context Protocol** bridge. Lets MCP-aware
agents (Warp, Cursor, Claude Desktop, …) drive a real debugger — set
breakpoints, step through code, evaluate expressions in scope — instead of
guessing at runtime state.

Today's coding agents debug by adding `print` statements, running, reading
output, repeating. This is slow, low-fidelity, and loses information at every
step. With this server, an agent can:

- Set a breakpoint at the line of a failing assertion
- Launch the failing test under the debugger
- When it pauses, evaluate any local variable in the frame
- Step into the suspicious function call
- Find the root cause in seconds rather than print-rounds

#### Tools

| Tool | DAP request | Purpose |
|---|---|---|
| `debug_launch(program, args, cwd, env)` | `launch` | Start a Python program under debugpy |
| `debug_set_breakpoint(file, line, condition?)` | `setBreakpoints` | Place a breakpoint, optionally conditional |
| `debug_list_breakpoints()` | (cached) | All breakpoints set this session |
| `debug_continue()` | `continue` | Resume execution |
| `debug_step_over()` / `step_in()` / `step_out()` | `next`/`stepIn`/`stepOut` | Single-step |
| `debug_pause()` | `pause` | Asynchronously pause running execution |
| `debug_evaluate(expression, frame_id?)` | `evaluate` | Evaluate an expression in scope |
| `debug_stack_trace(thread_id?)` | `stackTrace` | Call stack of paused thread |
| `debug_scopes(frame_id)` | `scopes` | Locals/globals/closure for a frame |
| `debug_variables(variables_reference)` | `variables` | Expand a variable reference |
| `debug_threads()` | `threads` | List running threads |
| `debug_terminate()` | `disconnect` | End the debug session |

#### Resources

- `debug://session-state` — running / paused / terminated, plus `stopped` info
- `debug://breakpoints` — all breakpoints, grouped by source
- `debug://output/stdout` — captured program stdout
- `debug://output/stderr` — captured program stderr

#### Architecture

```
┌────────────────┐         ┌─────────────────────┐         ┌──────────────┐
│  Agent         │  MCP    │  glasspane       │   DAP   │  debugpy     │
│  (Warp / etc)  │◄───────►│  (FastMCP server)   │◄───────►│  (Python)    │
└────────────────┘         └─────────────────────┘         └──────────────┘
```

The bridge is language-agnostic at the architectural layer. v1 ships a
`DebugpyAdapter`; later adapters target `lldb-dap` (C/C++/Rust),
`vscode-js-debug` (JS/TS), `delve` (Go), JDB, etc.

## Setup

```bash
cd /Users/david/personal/glasspane
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

## Running

### Standalone

```bash
python -m glasspane.server
```

The server speaks MCP over stdio. Pair it with any MCP client.

### In Warp (`~/.warp/.mcp.json`)

```json
{
  "glasspane": {
    "command": "/Users/david/personal/glasspane/.venv/bin/python",
    "args": ["-m", "glasspane.server"]
  }
}
```

### Smoke test against an example bug

```bash
# Run normally to see the bug:
python examples/buggy_aggregation.py
# Expected total: 250
# Got: 0

# Then ask an agent: "Use glasspane to find the bug in
# examples/buggy_aggregation.py and explain it." The agent should:
#   1. debug_launch the file
#   2. debug_set_breakpoint at line 27 (`total = sum(...)`)
#   3. debug_continue
#   4. debug_evaluate("filtered") -> []
#   5. debug_evaluate("orders")    -> [{value: 100}, ...]
#   6. notice the > vs >= mismatch on line 25
```

## Tests

```bash
pytest                              # unit + integration tests
pytest -k 'not integration'         # unit only (no debugpy spawn)
```

The unit tests stub the DAP transport with in-memory streams. The integration
test spawns a real `debugpy` subprocess and runs through a paused → evaluate →
continue cycle on `examples/buggy_aggregation.py`.

## Status

v1 — Python only via debugpy. Multi-language adapters are designed-for but not
shipped.

## Related

This repo is the working POC behind a proposed Warp ticket: *"First-class DAP
debugger integration via MCP for agent code investigation."* Linking the repo
in the ticket lets reviewers see the exact tool surface, run the integration
test themselves, and verify end-to-end with their own debugger.

## License

MIT — see [LICENSE](LICENSE).
