# glasspane

> A pane through which an AI agent can see into a running program.

[![CI](https://github.com/david-engelmann/glasspane/actions/workflows/ci.yml/badge.svg)](https://github.com/david-engelmann/glasspane/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/glasspane)](https://pypi.org/project/glasspane/)
[![Release](https://img.shields.io/github/v/release/david-engelmann/glasspane)](https://github.com/david-engelmann/glasspane/releases/latest)
[![MCP Registry](https://img.shields.io/badge/MCP%20Registry-io.github.david--engelmann%2Fglasspane-0f172a)](https://registry.modelcontextprotocol.io/v0/servers?search=glasspane)
[![Glama](https://img.shields.io/badge/Glama-verified-22c55e)](https://glama.ai/mcp/servers/david-engelmann/glasspane)
[![HOL Guard](https://img.shields.io/badge/HOL%20Guard-A%20(100%2F100)-22c55e)](https://github.com/david-engelmann/glasspane/attestations/85418685)
[![Docs](https://img.shields.io/badge/docs-github%20pages-2dd4bf)](https://david-engelmann.github.io/glasspane/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](https://github.com/david-engelmann/glasspane/blob/main/pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://github.com/david-engelmann/glasspane/blob/main/LICENSE)

A **Debug Adapter Protocol ↔ Model Context Protocol** bridge. Coding agents
stop guessing with `print()` loops and drive a real debugger instead —
breakpoints, stepping, stack frames, locals, and scoped expression evaluation
over MCP.

![Live terminal recording of glasspane debugging examples/buggy_aggregation.py](https://david-engelmann.github.io/glasspane/assets/demo.gif)

```text
┌──────────────┐         ┌──────────────────────┐         ┌─────────────────────┐
│  AI Agent    │  MCP    │  glasspane           │  DAP    │  debugpy.adapter    │
│  Claude/     │◄───────►│  (FastMCP, stdio)    │◄───────►│  lldb-dap (stdio)   │
│  Codex/Cursor│  stdio  │  timeouts + policy   │         │  dlv dap (1-shot)   │
└──────────────┘         └──────────────────────┘         └─────────────────────┘
```

Explicit `--allowed-root` workspace scoping, side-effect warnings baked into
the tool contract, per-request timeouts, and process-group teardown so orphaned
debuggees never linger.

---

## 60-Second Demo: Catch the Bug on the First Pass

Run [`examples/buggy_aggregation.py`](https://github.com/david-engelmann/glasspane/blob/main/examples/buggy_aggregation.py) normally:

```bash
python examples/buggy_aggregation.py
# Expected total: 200
# Got: 0
```

**Before (`print()` debugging):** edit file → add `print()` → rerun → read
output → edit again → add another `print()` → rerun → remember to revert all
the temporary prints.

**After (`glasspane`):** zero edits, one breakpoint, root cause immediately:

```text
1. debug_launch(program=".../examples/buggy_aggregation.py", stop_on_entry=True)
   → {"status": "running", "adapter": "debugpy", ...}

2. debug_wait_for_stop(timeout_seconds=10.0)
   → {"status": "paused", "stopped": {"thread_id": 1, "reason": "entry", ...}}

3. debug_set_breakpoint(file=".../examples/buggy_aggregation.py", line=26)
   → {"breakpoints": [{"line": 26, "verified": true, ...}]}

4. debug_continue() → debug_wait_for_stop(timeout_seconds=10.0)
   → {"status": "paused", "stopped": {"thread_id": 1, "reason": "breakpoint", ...}}

5. debug_stack_trace()
   → frame 2: aggregate_qualified_orders, line 26

6. debug_evaluate(expression="filtered")
   → {"result": "[]", "type": "list", ...}

7. debug_evaluate(expression="orders")
   → {"result": "[{'id': 'A', 'value': 100}, {'id': 'B', 'value': 100}, {'id': 'C', 'value': 50}]", "type": "list", ...}

8. debug_terminate()
   → {"status": "terminated", "exit_code": 247}
```

`orders` has two items worth `100`, yet `filtered` is `[]` — pointing straight
to `o["value"] > threshold` instead of `>=` on line 25. For pure,
side-effect-free inspection, use `debug_scopes` + `debug_variables` instead of
`debug_evaluate`.

See [`examples/README.md`](https://github.com/david-engelmann/glasspane/blob/main/examples/README.md) for all 16 fixtures across Python (14 `buggy_*.py`), C (`buggy_total.c`), and Go (`buggy_total.go`).

---

## Verified Adapter Matrix

Only adapters with passing end-to-end integration tests are marked **Verified**.

| Language / Runtime | Adapter | Transport | Status | Tested With |
|---|---|---|---|---|
| **Python** | `debugpy` (`python -m debugpy.adapter`) | stdio | **Verified (macOS + Linux CI)** | `tests/test_debugpy_integration.py` (Python 3.10–3.13 Ubuntu CI; macOS 3.14) |
| **C** | `lldb-dap` | stdio | **Verified (macOS + Linux CI)** | `tests/test_lldb_integration.py` (Ubuntu `clang`/`lldb` CI; macOS Xcode 16.4) |
| **Go** | `delve` (`dlv dap --client-addr`) | 1-shot loopback | **Verified (macOS + Linux CI)** | `tests/test_dlv_integration.py` (Ubuntu CI; macOS Go 1.27.3, `dlv` 1.28.0) |
| C++ / Rust | `lldb-dap` | stdio | Untested | Same `lldb-dap` adapter; no integration test run yet |
| Node.js / TypeScript | `vscode-js-debug` | — | Planned | Not implemented |

Check what is installed on your machine:

```bash
glasspane doctor
```

---

## Install

Install from PyPI, from source, or via the GHCR OCI image:

```bash
# PyPI
pip install glasspane

# Local development install
git clone https://github.com/david-engelmann/glasspane.git
cd glasspane
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'

# Or pull the OCI image (includes debugpy + lldb-dap)
docker pull ghcr.io/david-engelmann/glasspane-mcp:latest
```

Requires Python `>=3.10`. `debugpy` is installed automatically; `lldb-dap`
comes from Xcode Command Line Tools on macOS or the `lldb` package on Linux.

Published distribution surfaces:
- **PyPI:** `pip install glasspane` ([pypi.org/project/glasspane](https://pypi.org/project/glasspane/))
- **GitHub Releases:** wheel, sdist, and `SHA256SUMS.txt` on every `v*` tag
- **GHCR OCI image:** `ghcr.io/david-engelmann/glasspane-mcp:latest` (`debugpy` + `lldb-dap`)
- **Official MCP Registry:** `io.github.david-engelmann/glasspane`
- **Glama:** [glama.ai/mcp/servers/david-engelmann/glasspane](https://glama.ai/mcp/servers/david-engelmann/glasspane)
- **Plugin manifests:** `plugin.json`, `.claude-plugin/`, `.cursor-plugin/`, `.codex-plugin/`, `gemini-extension.json`, and self-contained `plugin/` bundle (HOL Guard `A` / `100/100`, Sigstore-attested)

---

## Configure Your MCP Client

Use `glasspane mcp-config` to generate exact snippets with your active Python
interpreter and `--allowed-root` scoping:

```bash
glasspane mcp-config --client claude-code --allowed-root /path/to/repo
glasspane mcp-config --client codex       --allowed-root /path/to/repo
glasspane mcp-config --client cursor      --allowed-root /path/to/repo
glasspane mcp-config --client warp        --allowed-root /path/to/repo
```

### Claude Code

```bash
claude mcp add glasspane -- /path/to/glasspane/.venv/bin/python -m glasspane.server --allowed-root /path/to/repo
```

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.glasspane]
command = "/path/to/glasspane/.venv/bin/python"
args = ["-m", "glasspane.server", "--allowed-root", "/path/to/repo"]
```

### Cursor (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "glasspane": {
      "command": "/path/to/glasspane/.venv/bin/python",
      "args": ["-m", "glasspane.server", "--allowed-root", "/path/to/repo"]
    }
  }
}
```

### Warp (`~/.warp/.mcp.json`)

```json
{
  "glasspane": {
    "command": "/path/to/glasspane/.venv/bin/python",
    "args": ["-m", "glasspane.server", "--allowed-root", "/path/to/repo"]
  }
}
```

---

## MCP Tools & Resources

### Tools

| Tool | DAP request | Purpose | Safety |
|---|---|---|---|
| `debug_launch(program, args?, cwd?, env?, adapter?, stop_on_entry?)` | `launch` | Launch a program under `debugpy`, `lldb-dap`, or `delve` | Destructive; scoped by `--allowed-root` |
| `debug_set_breakpoint(file, line, condition?)` | `setBreakpoints` | Place or update a line breakpoint (optional condition) | Destructive when `condition` is set |
| `debug_remove_breakpoint(file, line)` | `setBreakpoints` | Remove a breakpoint at `(file, line)` | Stateful |
| `debug_clear_breakpoints(file?)` | `setBreakpoints` | Clear breakpoints in one file or all files | Stateful |
| `debug_list_breakpoints()` | (cached) | List all breakpoints grouped by file | Read-only |
| `debug_wait_for_stop(timeout_seconds?)` | (event wait) | Block until paused or terminated (bounded timeout) | Stateful |
| `debug_continue()` | `continue` | Resume execution | Stateful |
| `debug_step_over()` / `debug_step_in()` / `debug_step_out()` | `next`/`stepIn`/`stepOut` | Single-step execution | Stateful |
| `debug_pause(thread_id?)` | `pause` | Interrupt running execution (auto-discovers thread ID) | Stateful |
| `debug_evaluate(expression, frame_id?, context?)` | `evaluate` | Evaluate an expression in scope (`context="watch"` default) | Destructive; can have side effects |
| `debug_stack_trace(thread_id?)` | `stackTrace` | Call stack of the paused thread | Read-only |
| `debug_scopes(frame_id)` | `scopes` | Locals/globals/closure scopes for a frame | Read-only |
| `debug_variables(variables_reference)` | `variables` | Expand a scope or compound variable | Read-only |
| `debug_threads()` | `threads` | List running threads | Read-only |
| `debug_terminate()` | `disconnect` | Disconnect and terminate the full process group | Destructive |

### Resources

- `debug://session-state` — state (`no_session` / `running` / `paused` / `terminated`), adapter, target, stopped info, exit code, disconnect reason, truncation flags
- `debug://breakpoints` — active breakpoints grouped by canonical file path
- `debug://output/stdout` — captured stdout (bounded ring buffer, default 1 MiB)
- `debug://output/stderr` — captured stderr (bounded ring buffer, default 1 MiB)

---

## Security & Safety

See [SECURITY.md](https://github.com/david-engelmann/glasspane/blob/main/SECURITY.md) for the full threat model and policy details.
Highlights:

- **`--allowed-root DIR`** (or `GLASSPANE_ALLOWED_ROOTS`): restricts launch
  targets, `cwd`, and breakpoint paths after symlink resolution.
- **`debug_evaluate` defaults to `context="watch"`**: Python assignment
  statements are rejected unless you explicitly restart with `--allow-repl` (or
  `GLASSPANE_ALLOW_REPL=1`). Function calls and expressions can still have side
  effects — prefer `debug_scopes` + `debug_variables` for pure reads.
- **No lingering processes**: adapters run in their own POSIX process group
  and are terminated and reaped on errors, timeouts, `debug_terminate`, and
  server shutdown.
- **Bounded protocol handling**: per-request DAP timeouts (`--timeout`,
  default `30s`), framing/JSON limits (`16 MiB` max body), reverse-request
  rejection, and drained bounded output buffers (`--max-output-bytes`).

---

## Development

```bash
ruff check glasspane tests
ruff format --check glasspane tests
mypy glasspane
pytest -v -m "not integration"   # unit + protocol + security tests
pytest -v -m integration         # real debugpy + lldb-dap + delve tests
```

See [CONTRIBUTING.md](https://github.com/david-engelmann/glasspane/blob/main/CONTRIBUTING.md), [CODE_OF_CONDUCT.md](https://github.com/david-engelmann/glasspane/blob/main/CODE_OF_CONDUCT.md), and [CHANGELOG.md](https://github.com/david-engelmann/glasspane/blob/main/CHANGELOG.md).

## License

MIT — see [LICENSE](https://github.com/david-engelmann/glasspane/blob/main/LICENSE).
