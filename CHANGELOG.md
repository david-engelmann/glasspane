# Changelog

All notable changes to `glasspane` are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
