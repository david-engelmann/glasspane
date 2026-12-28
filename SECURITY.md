# Security Policy

`glasspane` bridges MCP-aware AI agents to live debuggers (`debugpy`, `node`,
`lldb-dap`, and `delve`). Because debugging inherently executes local programs and evaluates
expressions inside a target process, treat `glasspane` as a **local developer
tool operating within the trust boundary of the host user account**.

## Safety Controls

1. **Workspace scoping (`--allowed-root` / `GLASSPANE_ALLOWED_ROOTS`)**
   - Pass one or more `--allowed-root /path/to/repo` flags (or set
     `GLASSPANE_ALLOWED_ROOTS`) to restrict `debug_launch` targets, `cwd`,
     breakpoint paths, and `debug_inspect` source snippet reads strictly to
     those directories after symlink resolution. Files outside allowed roots
     are never read into inspection snapshots.
   - Regular-file checks on `program` and directory checks on `cwd` are always
     enforced; dotted identifier checks apply to `module`; null bytes, invalid
     environment keys, and out-of-range timeouts are rejected.
   - `python_executable` (used to launch a project virtualenv interpreter under
     `debugpy`) is checked as an executable regular file **without** resolving
     symlinks (preserving `pyvenv.cfg` discovery) and is intentionally not
     restricted to `allowed_roots`, since system/pyenv/conda interpreters often
     live outside the workspace.

2. **Expression evaluation side effects (`debug_evaluate`, breakpoint conditions)**
   - Both `debug_evaluate` and conditional/hit-count/logpoint breakpoints execute inside
     the paused debuggee process and **can have side effects** (calling
     functions, mutating objects, performing I/O).
   - `debug_evaluate` defaults to `context="watch"`, which rejects assignment
     statements under Python (`debugpy`). It does **not** sandbox function calls
     or expression side effects.
   - `context="repl"` (full statement execution) is **disabled by default** and
     requires explicit opt-in via `--allow-repl` (or `GLASSPANE_ALLOW_REPL=1`).
   - Prefer `debug_inspect`, `debug_stack_trace`, `debug_scopes`, and
     `debug_variables` for pure inspection without evaluating expressions.

3. **Process isolation, timeouts, and teardown**
   - `debugpy` (`python -m debugpy.adapter`), `node` (built-in V8 Inspector bridge),
     and `lldb-dap` communicate over stdio pipes — no listening TCP socket is bound.
   - `debug_attach` restricts TCP attaches to loopback hosts (`127.0.0.1`,
     `localhost`, `::1`) unless explicitly started with `--allow-remote-attach`
     (or `GLASSPANE_ALLOW_REMOTE_ATTACH=1`), and defaults `debug_terminate` to
     non-destructive detach (`terminateDebuggee=False`) for attach sessions.
   - `delve` uses `dlv dap --client-addr=127.0.0.1:<port>`: `glasspane` binds an
     ephemeral loopback listener for a single connection and closes the listener
     immediately once `dlv` connects.
   - Each adapter runs in its own POSIX process group (`start_new_session=True`),
     and `debug_terminate` / server shutdown terminates and reaps the full
     process group so orphaned debuggees do not linger.
   - Every DAP request enforces a timeout (default `30s`, configurable via
     `--timeout` / `GLASSPANE_REQUEST_TIMEOUT`, bounded to `0.1s–300s`).
   - Incoming DAP frames enforce header size, header count, JSON object shape,
     and body size limits (`16 MiB`).
   - Subprocess stderr and DAP stdout/stderr buffers are bounded (default
     `1 MiB` per stream) and drained continuously so noisy debuggees cannot
     deadlock pipes or exhaust memory.

4. **MCP Tool Annotations**
   - All 22 tools declare MCP `ToolAnnotations`: `debug_launch`, `debug_attach`,
     `debug_evaluate`, `debug_set_breakpoint`, and `debug_terminate` are marked
     `destructiveHint=True`; pure inspection tools (`debug_inspect`,
     `debug_get_output`, `debug_exception_info`, `debug_stack_trace`,
     `debug_scopes`, `debug_variables`, `debug_threads`,
     `debug_list_breakpoints`) are marked `readOnlyHint=True`.

## Reporting a Vulnerability

Please report security issues privately via GitHub Security Advisories at
<https://github.com/david-engelmann/glasspane/security/advisories/new> rather
than opening a public issue. Include reproduction steps, the adapter and Python
version, and any relevant configuration flags.
