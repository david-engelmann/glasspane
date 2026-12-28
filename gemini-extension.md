# glasspane

Use `glasspane` to investigate runtime bugs with a real debugger instead of
adding temporary `print()` statements.

## Standard Workflow

1. Launch with zero-race compound startup: `debug_launch(program=..., breakpoints=[{"file": ..., "line": ...}], wait_for_stop=True, include_snapshot=True)` (`adapter="auto"` infers `debugpy`, `node` for JS/TS, `lldb-dap` for C/C++/Rust, or `delve` for Go; use `module="pytest"` for Python test suites; project `.venv` is auto-detected).
2. For already-running processes or debug servers, call `debug_attach` (loopback-only by default; `debug_terminate` detaches safely). For non-breaking traces, pass `log_message="x={x}"` on `debug_set_breakpoint`.
3. Use `debug_step_over(wait=True, include_snapshot=True)` (or `debug_step_in` / `debug_step_out` / `debug_continue`) for 1-call stepping with `changed_locals` / `added_locals` diffs.
4. Inspect state with `debug_inspect()`, `debug_exception_info()`, `debug_get_output()`, or `debug_stack_trace()` / `debug_scopes()` / `debug_variables()` first (pure reads, zero side effects).
5. Use `debug_evaluate(expression)` only when needed (`context="watch"` is default; expressions can still have side effects).
6. Always finish with `debug_terminate()` so launched process groups and temp binaries are cleaned up.
