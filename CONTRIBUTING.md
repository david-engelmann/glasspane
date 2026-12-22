# Contributing

Thanks for helping improve `glasspane`.

## Development Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

## Checks Before Opening a PR

```bash
ruff check glasspane tests
ruff format --check glasspane tests
mypy glasspane
pytest -v -m "not integration"   # unit + safety tests (no debugger spawn)
pytest -v -m integration         # live debugpy + lldb-dap tests (skips missing adapters)
```

Check which adapters are installed locally:

```bash
glasspane doctor
```

## Adapter Support Policy

Never claim support for a DAP adapter in docs or `glasspane doctor` until it
has an integration test passing end-to-end against a real fixture. Planned
adapters (Go `delve`, Node/TS `vscode-js-debug`) should stay clearly labeled
as planned/unimplemented until verified.

## Commit Style

Keep commits small, focused, and descriptive (Conventional Commits style:
`feat:`, `fix:`, `docs:`, `test:`, `ci:`).
