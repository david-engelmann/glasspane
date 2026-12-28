---
name: glasspane-debugging
description: Debug Python, JavaScript, TypeScript, C, C++, Rust, and Go programs live via glasspane MCP tools using zero-race breakpoints, logpoints, stepping diffs, and variable inspection instead of print() loops.
---

# Debugging with glasspane

When investigating a runtime bug, wrong output, or unexpected state change:

1. Check installed adapters if unsure: run `glasspane doctor` (verified: `debugpy` for Python, `node` for JS/TS with zero npm downloads, `lldb-dap` for C/C++ and Linux CI-verified Rust, `delve` for Go).
2. **Preferred 2-call zero-race launch:** pass `breakpoints=[{"file": ..., "line": ...}]` (and optional `exception_filters=["uncaught"]`), `wait_for_stop=True`, and `include_snapshot=True` to `debug_launch(...)`.
   - `adapter="auto"` infers `debugpy` (`.py`/`.pyw`/`module`), `node` (`.js`/`.mjs`/`.cjs`/`.ts`/`.mts`/`.cts`), `delve` (`.go`/`_test.go`), or `lldb-dap` (ELF/Mach-O/PE binaries).
   - For Python test suites, use `module="pytest"` with `args=["-q", "path/to/test.py"]`. Project `.venv`/`venv` under `cwd` is auto-detected (or pass `python_executable`).
   - For already-running processes or debug servers, use `debug_attach` (loopback TCP for `debugpy`/`delve`, PID for `lldb-dap`/`delve`).
   - For non-breaking tracing without editing source files, pass `log_message="x={x}"` on `debug_set_breakpoint` (or inside initial `breakpoints`).
3. Use `debug_step_over(wait=True, include_snapshot=True)` / `debug_step_in` / `debug_step_out` / `debug_continue` for 1-call stepping with `changed_locals` / `added_locals` diffs.
4. Prefer **pure inspection** first: `debug_inspect` (or `debug_stack_trace` → `debug_scopes` → `debug_variables`), `debug_exception_info`, and `debug_get_output`.
5. Use `debug_evaluate(expression)` sparingly — it executes inside the paused debuggee and can mutate state even in the default `context="watch"` mode. `context="repl"` is disabled unless `--allow-repl` is explicitly configured.
6. Always end with `debug_terminate()` (reaps launched process groups and temp binaries; detaches attached targets by default).
