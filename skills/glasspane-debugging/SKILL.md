---
name: glasspane-debugging
description: Debug Python, C, Rust, and Go programs live via glasspane MCP tools using zero-race breakpoints, stepping, snapshots, and variable inspection instead of print() loops.
---

# Debugging with glasspane

When investigating a runtime bug, wrong output, or unexpected state change:

1. Check installed adapters if unsure: run `glasspane doctor` (verified adapters: `debugpy` for Python, `lldb-dap` for C and Linux CI-verified Rust, `delve` for Go).
2. **Preferred 2-call zero-race launch:** pass `breakpoints=[{"file": ..., "line": ...}]` (and optional `exception_filters=["uncaught"]`), `wait_for_stop=True`, and `include_snapshot=True` to `debug_launch(...)`.
   - `adapter="auto"` infers `debugpy` (`.py`/`.pyw`/`module`), `delve` (`.go`/`_test.go`), or `lldb-dap` (ELF/Mach-O/PE binaries).
   - For Python test suites, use `module="pytest"` with `args=["-q", "path/to/test.py"]`. Project `.venv`/`venv` under `cwd` is auto-detected (or pass `python_executable`).
   - For C/Rust (`lldb-dap`), compile with debug symbols (`cc -g -O0` or `rustc -g -C opt-level=0`) and pass the compiled binary as `program` while setting breakpoints on the `.c`/`.rs` source path.
   - For Go (`delve`), point `program` at a binary (`mode="exec"`), `.go` source (`mode="debug"`), or `*_test.go` file (`mode="test"`, temp binaries are auto-cleaned on exit).
3. Use `debug_step_over(wait=True, include_snapshot=True)` / `debug_step_in` / `debug_step_out` / `debug_continue` for 1-call stepping with source + locals snapshots.
4. Prefer **pure inspection** first: `debug_inspect` (or `debug_stack_trace` → `debug_scopes` → `debug_variables`), `debug_exception_info`, and `debug_get_output`.
5. Use `debug_evaluate(expression)` sparingly — it executes inside the paused debuggee and can mutate state even in the default `context="watch"` mode. `context="repl"` is disabled unless `--allow-repl` is explicitly configured.
6. Always end with `debug_terminate()` so the entire debuggee process group and temp binaries are cleaned up.
