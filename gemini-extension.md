# glasspane

Use `glasspane` to investigate runtime bugs with a real debugger instead of
adding temporary `print()` statements.

## Standard Workflow

1. Launch with `debug_launch(program=..., adapter="debugpy"|"lldb-dap"|"delve", stop_on_entry=True)`.
2. Call `debug_wait_for_stop()` to confirm the initial pause (avoids racing fast scripts).
3. Place breakpoints with `debug_set_breakpoint(file=..., line=...)`.
4. Call `debug_continue()` followed by `debug_wait_for_stop()`.
5. Inspect state with `debug_stack_trace()`, `debug_scopes(frame_id)`, and `debug_variables(variables_reference)` first (pure reads, zero side effects).
6. Use `debug_evaluate(expression)` only when needed (`context="watch"` is default; expressions can still have side effects).
7. Always finish with `debug_terminate()` so the debuggee process group is reaped cleanly.
