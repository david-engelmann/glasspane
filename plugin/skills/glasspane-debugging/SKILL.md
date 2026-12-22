---
name: glasspane-debugging
description: Debug Python, C, and Go programs live via glasspane MCP tools using breakpoints, stack frames, and variable inspection instead of print() loops.
---

# Debugging with glasspane

When investigating a runtime bug, wrong output, or unexpected state change:

1. Check installed adapters if unsure: run `glasspane doctor` (verified adapters: `debugpy` for Python, `lldb-dap` for C, `delve` for Go).
2. **Never race fast scripts:** call `debug_launch(program=..., adapter=..., stop_on_entry=True)`, then `debug_wait_for_stop()`.
3. Set breakpoints on the suspicious line(s) with `debug_set_breakpoint(file=..., line=...)`.
   - For C (`lldb-dap`), compile with `-g -O0` first and pass the compiled binary as `program` while setting breakpoints on the `.c` source path.
   - For Go (`delve`), compiling with `go build -gcflags="all=-N -l"` and passing the binary (`mode="exec"`) is fastest and avoids build delays.
4. Resume with `debug_continue()` and wait with `debug_wait_for_stop(timeout_seconds=10.0)`.
5. Prefer **pure inspection** first: `debug_stack_trace()` → `debug_scopes(frame_id)` → `debug_variables(variables_reference)`.
6. Use `debug_evaluate(expression)` sparingly — it executes inside the paused debuggee and can mutate state even in the default `context="watch"` mode. `context="repl"` is disabled unless `--allow-repl` is explicitly configured.
7. Always end with `debug_terminate()` so the entire debuggee process group is terminated and reaped.
