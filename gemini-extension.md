# glasspane

Use `glasspane` to investigate runtime bugs with a real debugger instead of
adding temporary `print()` statements.

## Standard Workflow

1. Launch with zero-race compound startup: `debug_launch(program=..., breakpoints=[{"file": ..., "line": ...}], wait_for_stop=True, include_snapshot=True)` (`adapter="auto"` infers `debugpy`, `lldb-dap`, or `delve`; use `module="pytest"` for Python test suites; project `.venv` is auto-detected).
2. Use `debug_step_over(wait=True, include_snapshot=True)` (or `debug_step_in` / `debug_step_out` / `debug_continue`) for 1-call stepping with source + locals snapshots.
3. Inspect state with `debug_inspect()`, `debug_exception_info()`, `debug_get_output()`, or `debug_stack_trace()` / `debug_scopes()` / `debug_variables()` first (pure reads, zero side effects).
4. Use `debug_evaluate(expression)` only when needed (`context="watch"` is default; expressions can still have side effects).
5. Always finish with `debug_terminate()` so the debuggee process group and temp binaries are cleaned up.
