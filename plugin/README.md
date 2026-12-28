# glasspane plugin

This directory packages `glasspane` as a self-contained Claude Code / HOL
plugin. It registers the `glasspane` MCP server and ships the
`glasspane-debugging` skill, which teaches an agent how to debug with real
breakpoints, stack frames, and variable inspection instead of `print()` loops.

## Prerequisites

The plugin runs `glasspane` over stdio, so `glasspane` must be installed on
your `PATH` (requires Python >=3.10):

```sh
pip install glasspane
glasspane doctor
```

Verified adapters:
- **Python** via `debugpy` (installed with `glasspane`; auto-detects project `.venv`, supports `module="pytest"`, logpoints, and `attach`)
- **JavaScript & TypeScript** via built-in `node` V8 Inspector bridge (zero npm downloads; TS requires Node >= 22.6)
- **C, C++ & Rust (Linux CI)** via `lldb-dap` (Xcode Command Line Tools on macOS or `lldb` on Linux)
- **Go** via `delve` (`go install github.com/go-delve/delve/cmd/dlv@latest`; supports `exec`, `.go`, `*_test.go` with temp-binary cleanup, and `attach`)

## Security

Use `--allowed-root` (or `GLASSPANE_ALLOWED_ROOTS`) to scope debug targets,
`cwd`, and breakpoint paths. `debug_evaluate` defaults to `context="watch"`
and rejects Python assignments unless `--allow-repl` is explicitly passed.
See `SECURITY.md` for full details.
