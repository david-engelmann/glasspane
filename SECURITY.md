# Security Policy

`glasspane` bridges MCP-aware AI agents to live debuggers (`debugpy` and
`lldb-dap`). Because debugging inherently executes local programs and evaluates
expressions inside a target process, treat `glasspane` as a **local developer
tool operating within the trust boundary of the host user account**.

## Safety Controls

1. **Workspace scoping (`--allowed-root` / `GLASSPANE_ALLOWED_ROOTS`)**
   - Pass one or more `--allowed-root /path/to/repo` flags (or set
     `GLASSPANE_ALLOWED_ROOTS`) to restrict `debug_launch` targets, `cwd`, and
     breakpoint paths strictly to those directories after symlink resolution.
   - Regular-file checks on `program` and directory checks on `cwd` are always
     enforced; null bytes, invalid environment keys, and out-of-range timeouts
     are rejected.

2. **Expression evaluation side effects (`debug_evaluate`, breakpoint conditions)**
   - Both `debug_evaluate` and conditional breakpoints execute inside the paused
     debuggee process and **can have side effects** (calling functions, mutating
     objects, performing I/O).
   - `debug_evaluate` defaults to `context="watch"`, which rejects assignment
     statements under Python (`debugpy`). It does **not** sandbox function calls
     or expression side effects.
   - `context="repl"` (full statement execution) is **disabled by default** and
     requires explicit opt-in via `--allow-repl` (or `GLASSPANE_ALLOW_REPL=1`).
   - Prefer `debug_stack_trace`, `debug_scopes`, and `debug_variables` for pure
     inspection without evaluating expressions.

3. **Process isolation, timeouts, and teardown**
   - `debugpy` (`python -m debugpy.adapter`) and `lldb-dap` communicate over
     stdio pipes — no listening TCP socket is bound.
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
   - All tools declare MCP `ToolAnnotations`: `debug_launch`, `debug_evaluate`,
     `debug_set_breakpoint`, and `debug_terminate` are marked
     `destructiveHint=True`; pure inspection tools are marked
     `readOnlyHint=True`.

## Reporting a Vulnerability

Please report security issues privately via GitHub Security Advisories at
<https://github.com/david-engelmann/glasspane/security/advisories/new> rather
than opening a public issue. Include reproduction steps, the adapter and Python
version, and any relevant configuration flags.
