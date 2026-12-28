# Changelog

All notable changes to `glasspane` are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.4.0] - 2026-12-28

### Added
- **Zero-dependency Node.js & TypeScript adapter (`adapter="node"`)**: built-in
  `_node_dap_bridge.mjs` speaks DAP over stdio to Node's V8 Inspector
  (`--inspect-brk=127.0.0.1:0`) with zero npm downloads or `vscode-js-debug`
  required. Verified live on both JavaScript and TypeScript (Node >= 22.6).
- **C++ (`lldb-dap`) verified end-to-end**: added `examples/buggy_total.cpp` and
  `tests/test_cpp_lldb_integration.py` (passing on macOS and Ubuntu CI),
  bringing `glasspane` to **6 verified languages / 7 targets** (Python,
  JavaScript, TypeScript, Go, C, C++, Rust).
- **Non-breaking logpoints (`log_message`)**: supported on
  `debug_set_breakpoint` and initial compound `breakpoints`, preserved across
  sibling updates/removals, and verified live on both `debugpy` and `node`.
- **Changed-locals diffs (`changed_locals`, `added_locals`)**: `debug_inspect`
  tracks prior local values per `(file, function)` and surfaces exact
  before/after diffs across steps.
- **V8 `Block` + `Local` scope merging**: `debug_inspect` merges non-expensive
  `Local`/`Locals`/`Block` scopes so JS/TS `const`/`let` bindings appear
  directly in `snapshot.locals`.
- **`debug_attach` & non-destructive detach**: attach to listening DAP servers
  (`debugpy`/`delve` `port`) or local PIDs (`lldb-dap`/`delve`), loopback-only
  by default (`--allow-remote-attach` / `GLASSPANE_ALLOW_REMOTE_ATTACH=1` to
  opt in). `debug_terminate` defaults to `terminate_debuggee=False` for attach
  sessions.
- **Built-in MCP prompt templates**: `debug_failing_test`,
  `diagnose_exception`, and `trace_without_editing`.
- **Container & CI upgrades**: added `node-linux` (Node 22) CI job, bundled
  `*.mjs` in wheel/sdist via `package-data`, and added `nodejs` to `Dockerfile`.

### Changed
- Pointed HOL Guard badge/link to `/attestations` so it always displays the
  latest release attestation.

## [0.3.0] - 2026-12-28

### Added
- **Zero-race compound launch**: `debug_launch` now accepts `breakpoints`,
  `exception_filters`, `wait_for_stop`, `timeout_seconds`, and
  `include_snapshot` — registering breakpoints and exception filters between DAP
  `initialized` and `configurationDone` and returning a full inspection snapshot
  in a single call.
- **Side-effect-free `debug_inspect` snapshot tool**: returns stop metadata,
  subtle-frame-filtered call stack, `±context_lines` source snippet (strictly
  enforcing `--allowed-root`), bounded locals via pure `scopes`+`variables`
  (zero `evaluate` calls), exception details when stopped on an exception, and
  stdout/stderr tails.
- **1-call stepping & waiting**: `wait_for_stop`, `continue`, `step_over`,
  `step_in`, and `step_out` accept `wait` / `timeout_seconds` /
  `include_snapshot` (defaulting to previous non-blocking behavior for full
  backward compatibility).
- **Hit-count & exception breakpoints**: `hit_condition` on
  `debug_set_breakpoint` (preserved across sibling updates/removals), plus
  `debug_set_exception_breakpoints(filters)` and `debug_exception_info`.
- **Output tool**: read-only `debug_get_output(stream="both", tail_lines=100)`
  works both during execution and after termination.
- **Project `.venv` auto-detection & `module` launch**: `DebugpyAdapter` keeps
  `debugpy.adapter` on glasspane's own interpreter while auto-detecting
  `<cwd>/.venv`, `<cwd>/venv`, or `$VIRTUAL_ENV` (preserving venv symlinks so
  `pyvenv.cfg` works) and supporting dotted `module` targets such as
  `module="pytest"`.
- **`adapter="auto"` inference**: automatically selects `debugpy` (`.py`,
  `.pyw`, Python shebang, `module`), `delve` (`.go`, `*_test.go`), or `lldb-dap`
  (ELF, Mach-O, PE binaries).
- **Go `mode="test"` & temp-binary cleanup**: `DelveAdapter` runs package test
  mode for `*_test.go` files and registers compiled temp binaries in
  `AdapterSession.cleanup_paths` so `DebugSession.close()` removes them.
- **Rust (`lldb-dap`) verified on Linux CI**: added `examples/buggy_total.rs`
  and `tests/test_rust_lldb_integration.py`, passing end-to-end in Ubuntu CI.

### Fixed
- Handshake now fails immediately when a DAP adapter returns a `launch` error
  response before emitting `initialized` (instead of waiting for timeout), while
  preserving early-resolving `launch` compatibility for Delve.

## [0.2.4] - 2026-12-22

### Fixed
- Excluded `dist/SHA256SUMS.txt` from the `pypi-publish` job before running
  `pypa/gh-action-pypi-publish` (kept on the GitHub Release).

## [0.2.3] - 2026-12-22

### Added
- **PyPI Trusted Publishing** (`pip install glasspane`) configured for
  `david-engelmann/glasspane` (`release.yml`, environment `pypi`).
- **Glama MCP Directory listing** verified live at
  `https://glama.ai/mcp/servers/david-engelmann/glasspane`.
- **HOL (`hol.org`) self-contained `plugin/` bundle** and
  `.github/workflows/hol-plugin-release.yml` (HOL Guard `SCORE: 100`,
  `GRADE: A`, Sigstore-attested).

### Changed
- Updated `README.md`, `docs/index.html`, and `plugin/README.md` with
  `pip install glasspane`, PyPI and Glama badges/links, Official MCP Registry
  link, and HOL Guard Grade A attestation link.

## [0.2.2] - 2026-12-22

### Fixed
- Added `LABEL io.modelcontextprotocol.server.name="io.github.david-engelmann/glasspane"`
  to `Dockerfile` and shortened `listings/registry/server.json` description to
  satisfy official Model Context Protocol Registry ownership and schema checks.

## [0.2.1] - 2026-12-22

### Added
- **Agent plugin manifests & skill**: `plugin.json`, `.claude-plugin/plugin.json`,
  `.cursor-plugin/plugin.json`, `.codex-plugin/plugin.json`,
  `gemini-extension.json`, `gemini-extension.md`, and
  `skills/glasspane-debugging/SKILL.md`.
- **OCI container & MCP Registry publishing**: `Dockerfile` (Python 3.12 +
  `debugpy` + `lldb-dap`), `ghcr-publish` job in `release.yml`,
  `listings/registry/server.json`, and
  `.github/workflows/publish-mcp-registry.yml` (GitHub OIDC).
- **Docs & fixture index**: `examples/README.md` cataloging all 16 fixtures and
  `docs/privacy.html` deployed with GitHub Pages.

### Changed
- Isolated macOS advisory runs into `.github/workflows/macos-advisory.yml` so
  hosted macOS queue cancellations never mark CI or Release red.
- Updated `lldb-dap` and `delve` status to **Verified (macOS + Linux CI)**
  after green Ubuntu CI runs.
- Upgraded GitHub Actions (`checkout` v7, `setup-python` v7, `setup-go` v7,
  `download-artifact` v8, `upload-pages-artifact` v5.0.1).

## [0.2.0] - 2026-12-22

### Added
- **`LldbDapAdapter`** (`glasspane/adapters/lldb_dap_adapter.py`): stdio DAP
  adapter for native debug binaries via `lldb-dap`, verified end-to-end on C
  (`examples/buggy_total.c`) on macOS with Xcode `lldb-dap`.
- **`DelveAdapter`** (`glasspane/adapters/delve_adapter.py`): single-connection
  loopback (`dlv dap --client-addr`) adapter for Go binaries and `.go` sources,
  verified end-to-end on `examples/buggy_total.go` (`dlv` 1.28.0).
- **Live demo GIF, brand icons, social card & GitHub Pages site**:
  `assets/demo.gif`, `assets/social-card.png`, `assets/icon-*.png`,
  `docs/index.html`, and `.github/workflows/docs.yml`.
- **Registry & community files**: `glama.json`, `CODE_OF_CONDUCT.md`,
  `.github/ISSUE_TEMPLATE/`, `.github/PULL_REQUEST_TEMPLATE.md`, and
  `.github/dependabot.yml`.
- **Security & validation layer** (`glasspane/security.py`): `LaunchPolicy`,
  optional `--allowed-root` / `GLASSPANE_ALLOWED_ROOTS` workspace scoping with
  symlink resolution, regular-file/`cwd` checks, `env`/`args`/`line`/`timeout`
  validation, and `BoundedOutputBuffer`.
- **Lifecycle & inspection MCP tools**: `debug_wait_for_stop`,
  `debug_remove_breakpoint`, `debug_clear_breakpoints`, `adapter` and
  `stop_on_entry` parameters on `debug_launch`, and `ToolAnnotations` across
  every tool.
- **CLI subcommands**: `glasspane mcp-config --client {claude-code,codex,cursor,warp}`
  and `glasspane doctor`.
- **CI & release workflows**: `.github/workflows/ci.yml` (Ubuntu Python
  3.10–3.13, `ruff`, `mypy`, `pip-audit`, wheel/sdist checks, Linux `lldb`
  probe, and decoupled advisory `macos-latest`) and
  `.github/workflows/release.yml` (tag build + GitHub Release checksums +
  opt-in PyPI Trusted Publishing).
- **Community & safety docs**: `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`,
  and refreshed `README.md` with 60-second demo and tested adapter matrix.

### Changed
- **Breaking (safer default):** `debug_evaluate` now defaults to
  `context="watch"` (rejecting assignment statements in Python) instead of
  `"repl"`; `context="repl"` requires explicit `--allow-repl` /
  `GLASSPANE_ALLOW_REPL=1`.
- Switched `DebugpyAdapter` from `debugpy --listen` (loopback TCP + `attach`)
  to `python -m debugpy.adapter` (stdio + `launch`), eliminating listening
  sockets and enabling reliable `stop_on_entry=True`.
- `DebugSession.set_breakpoint` now normalizes paths and updates existing
  breakpoints at the same line instead of duplicating them.
- `DebugSession.evaluate` resolves the top frame ID when omitted instead of
  sending `"frameId": null`.
- `DebugSession.pause` queries `threads` to pick a real thread ID when none is
  known instead of guessing `1`.
- Removed the broken `glasspane-prompts = "server:main"` console script entry
  point from `pyproject.toml`.

### Fixed
- Fixed orphan subprocess leaks on failed launch/connect by running adapters in
  dedicated process groups and reaping them on errors, timeouts, `terminate`,
  and FastMCP lifespan shutdown.
- Fixed potential pipe-fill deadlocks by draining subprocess streams into
  bounded buffers.
- Added per-request DAP timeouts, serialized writes, header/body framing
  limits, JSON object validation, reverse-request error responses, and
  disconnect callbacks that wake `wait_for_stop` immediately.
- Fixed `DAPClient.request(..., timeout=None)` silently falling back to the
  default request timeout on held `launch` requests.
- Fixed off-by-one line numbers in `examples/buggy_aggregation.py`,
  `examples/buggy_recursion.py`, and `examples/buggy_state_machine.py` docstrings.

## [0.1.0] - 2026-05-08

### Added
- Initial DAP-to-MCP FastMCP server with `DebugpyAdapter`, `DAPClient`,
  `DebugSession`, Python demo fixtures, and unit/integration tests.
