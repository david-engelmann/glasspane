"""Security boundaries, input validation, and bounded buffers for glasspane."""

from __future__ import annotations

import math
import os
import stat
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_REQUEST_TIMEOUT = 30.0
MIN_TIMEOUT = 0.1
MAX_TIMEOUT = 300.0
DEFAULT_MAX_OUTPUT_BYTES = 1_048_576  # 1 MiB per stream
MAX_ENV_ENTRIES = 256
MAX_ENV_VALUE_BYTES = 32 * 1024
MAX_ARGS = 1024
MAX_ARG_BYTES = 32 * 1024
MAX_EXPRESSION_CHARS = 16_384
MAX_MODULE_CHARS = 256
MAX_CONDITION_CHARS = 4096
MAX_EXCEPTION_FILTERS = 32
MAX_INITIAL_BREAKPOINTS = 256
MAX_SOURCE_SNIPPET_FILE_BYTES = 2 * 1024 * 1024
ALLOWED_EVALUATE_CONTEXTS = ("watch", "hover", "repl")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class SecurityError(ValueError):
    """Raised when a request violates target scoping or input safety checks."""


class BoundedOutputBuffer:
    """In-memory UTF-8 chunk buffer capped at `max_bytes` (FIFO eviction)."""

    def __init__(self, max_bytes: int = DEFAULT_MAX_OUTPUT_BYTES) -> None:
        if max_bytes < 1:
            raise ValueError("max_bytes must be >= 1")
        self.max_bytes = max_bytes
        self._chunks: deque[tuple[str, int]] = deque()
        self._size = 0
        self.truncated = False

    def append(self, text: str) -> None:
        if not text:
            return
        encoded = text.encode("utf-8", errors="replace")
        size = len(encoded)
        if size >= self.max_bytes:
            tail = encoded[-self.max_bytes :].decode("utf-8", errors="ignore")
            self._chunks.clear()
            self._chunks.append((tail, len(tail.encode("utf-8", errors="replace"))))
            self._size = self._chunks[0][1]
            self.truncated = True
            return
        self._chunks.append((text, size))
        self._size += size
        while self._size > self.max_bytes and self._chunks:
            _, evicted = self._chunks.popleft()
            self._size -= evicted
            self.truncated = True

    def get_text(self) -> str:
        return "".join(chunk for chunk, _ in self._chunks)

    def chunks(self) -> list[str]:
        return [chunk for chunk, _ in self._chunks]

    def __len__(self) -> int:
        return self._size


def _parse_bool_env(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class LaunchPolicy:
    """Runtime safety policy applied to all debug sessions."""

    allowed_roots: tuple[Path, ...] | None = None
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES
    allow_repl_evaluate: bool = False
    allow_remote_attach: bool = False

    def __post_init__(self) -> None:
        if self.allowed_roots is not None:
            resolved = tuple(Path(r).expanduser().resolve() for r in self.allowed_roots)
            object.__setattr__(self, "allowed_roots", resolved)
        object.__setattr__(
            self,
            "request_timeout",
            validate_timeout(self.request_timeout, field_name="request_timeout"),
        )
        if isinstance(self.max_output_bytes, bool) or self.max_output_bytes < 1024:
            raise SecurityError("max_output_bytes must be an integer >= 1024")

    @classmethod
    def from_env(cls) -> LaunchPolicy:
        raw_roots = os.environ.get("GLASSPANE_ALLOWED_ROOTS", "").strip()
        allowed_roots: tuple[Path, ...] | None = None
        if raw_roots:
            parts = [p.strip() for p in raw_roots.split(os.pathsep) if p.strip()]
            if parts:
                allowed_roots = tuple(Path(p) for p in parts)

        raw_timeout = os.environ.get("GLASSPANE_REQUEST_TIMEOUT")
        timeout = DEFAULT_REQUEST_TIMEOUT
        if raw_timeout is not None and raw_timeout.strip():
            try:
                timeout = float(raw_timeout)
            except ValueError as exc:
                raise SecurityError(f"Invalid GLASSPANE_REQUEST_TIMEOUT: {raw_timeout!r}") from exc

        raw_max_output = os.environ.get("GLASSPANE_MAX_OUTPUT_BYTES")
        max_output = DEFAULT_MAX_OUTPUT_BYTES
        if raw_max_output is not None and raw_max_output.strip():
            try:
                max_output = int(raw_max_output)
            except ValueError as exc:
                raise SecurityError(
                    f"Invalid GLASSPANE_MAX_OUTPUT_BYTES: {raw_max_output!r}"
                ) from exc

        allow_repl = _parse_bool_env(os.environ.get("GLASSPANE_ALLOW_REPL"))
        allow_remote_attach = _parse_bool_env(os.environ.get("GLASSPANE_ALLOW_REMOTE_ATTACH"))
        return cls(
            allowed_roots=allowed_roots,
            request_timeout=timeout,
            max_output_bytes=max_output,
            allow_repl_evaluate=allow_repl,
            allow_remote_attach=allow_remote_attach,
        )


def _check_no_nul(value: str, field_name: str) -> None:
    if "\x00" in value:
        raise SecurityError(f"{field_name} must not contain null bytes")


def is_path_within_allowed_roots(path: Path, policy: LaunchPolicy) -> bool:
    """Return True when `path` is allowed by `policy.allowed_roots`."""
    if policy.allowed_roots is None:
        return True
    return any(path.is_relative_to(root) for root in policy.allowed_roots)


def _check_within_allowed_roots(path: Path, policy: LaunchPolicy, field_name: str) -> None:
    if not is_path_within_allowed_roots(path, policy):
        assert policy.allowed_roots is not None
        roots = ", ".join(str(r) for r in policy.allowed_roots)
        raise SecurityError(f"{field_name} ({path}) is outside allowed roots: {roots}")


def validate_cwd(
    cwd: str | None,
    policy: LaunchPolicy,
    default: Path | None = None,
) -> Path:
    if cwd is None:
        base = default if default is not None else Path.cwd()
        try:
            resolved_cwd = base.expanduser().resolve(strict=True)
        except (FileNotFoundError, OSError) as exc:
            raise SecurityError(f"cwd does not exist or cannot be resolved: {base!r}") from exc
    else:
        if not isinstance(cwd, str) or not cwd.strip():
            raise SecurityError("cwd must be a non-empty directory path when provided")
        _check_no_nul(cwd, "cwd")
        try:
            resolved_cwd = Path(cwd).expanduser().resolve(strict=True)
        except (FileNotFoundError, OSError) as exc:
            raise SecurityError(f"cwd does not exist or cannot be resolved: {cwd!r}") from exc

    try:
        cwd_mode = os.stat(resolved_cwd).st_mode
    except OSError as exc:
        raise SecurityError(f"cannot stat cwd {resolved_cwd}: {exc}") from exc
    if not stat.S_ISDIR(cwd_mode):
        raise SecurityError(f"cwd must be a directory: {resolved_cwd}")

    _check_within_allowed_roots(resolved_cwd, policy, "cwd")
    return resolved_cwd


def validate_module(module: str) -> str:
    if not isinstance(module, str) or not module.strip():
        raise SecurityError("module must be a non-empty dotted Python module name")
    _check_no_nul(module, "module")
    cleaned = module.strip()
    if len(cleaned) > MAX_MODULE_CHARS:
        raise SecurityError(f"module exceeds {MAX_MODULE_CHARS} characters")
    segments = cleaned.split(".")
    if not all(seg.isidentifier() for seg in segments):
        raise SecurityError(f"module must be a valid dotted Python identifier (got {module!r})")
    return cleaned


def validate_launch_target(
    program: str | None,
    module: str | None,
    cwd: str | None,
    policy: LaunchPolicy,
) -> tuple[Path | None, str | None, Path]:
    has_program = program is not None
    has_module = module is not None
    if has_program == has_module:
        raise SecurityError("Provide exactly one of `program` or `module`")
    if has_program:
        assert program is not None
        resolved_program, resolved_cwd = validate_program_and_cwd(program, cwd, policy)
        return resolved_program, None, resolved_cwd
    assert module is not None
    clean_module = validate_module(module)
    resolved_cwd = validate_cwd(cwd, policy, default=Path.cwd())
    return None, clean_module, resolved_cwd


def validate_python_executable(python_executable: str) -> str:
    """Validate a Python interpreter path WITHOUT resolving venv symlinks.

    Python virtual environments locate `pyvenv.cfg` relative to `argv[0]` before
    symlink resolution; calling `Path.resolve()` strips the venv and falls back
    to the base interpreter without the project's `site-packages`.
    """
    if not isinstance(python_executable, str) or not python_executable.strip():
        raise SecurityError("python_executable must be a non-empty path")
    _check_no_nul(python_executable, "python_executable")
    abs_path = os.path.abspath(os.path.expanduser(python_executable))
    try:
        st = os.stat(abs_path)
    except OSError as exc:
        raise SecurityError(
            f"python_executable does not exist or cannot be accessed: {python_executable!r}"
        ) from exc
    if not stat.S_ISREG(st.st_mode):
        raise SecurityError(f"python_executable must be a regular file: {abs_path}")
    if not os.access(abs_path, os.X_OK):
        raise SecurityError(f"python_executable is not executable: {abs_path}")
    return abs_path


def validate_condition(condition: str | None, field_name: str = "condition") -> str | None:
    if condition is None:
        return None
    if not isinstance(condition, str):
        raise SecurityError(f"{field_name} must be a string")
    _check_no_nul(condition, field_name)
    if len(condition) > MAX_CONDITION_CHARS:
        raise SecurityError(f"{field_name} exceeds {MAX_CONDITION_CHARS} characters")
    return condition.strip() or None


def validate_breakpoint_specs(
    breakpoints: list[dict[str, Any]] | None,
    policy: LaunchPolicy,
) -> list[dict[str, Any]]:
    if breakpoints is None:
        return []
    if not isinstance(breakpoints, list):
        raise SecurityError("breakpoints must be a list of breakpoint dicts")
    if len(breakpoints) > MAX_INITIAL_BREAKPOINTS:
        raise SecurityError(f"breakpoints exceeds maximum count of {MAX_INITIAL_BREAKPOINTS}")
    normalized: list[dict[str, Any]] = []
    for idx, raw in enumerate(breakpoints):
        if not isinstance(raw, dict):
            raise SecurityError(f"breakpoints[{idx}] must be a dict")
        if "file" not in raw or "line" not in raw:
            raise SecurityError(f"breakpoints[{idx}] must include 'file' and 'line'")
        resolved_file = validate_source_file(raw["file"], policy)
        clean_line = validate_line(raw["line"])
        clean_condition = validate_condition(raw.get("condition"), "condition")
        clean_hit = validate_condition(raw.get("hit_condition"), "hit_condition")
        clean_log = validate_condition(raw.get("log_message"), "log_message")
        normalized.append(
            {
                "file": str(resolved_file),
                "line": clean_line,
                "condition": clean_condition,
                "hit_condition": clean_hit,
                "log_message": clean_log,
            }
        )
    return normalized


def validate_attach_target(
    host: str | None,
    port: int | None,
    pid: int | None,
    policy: LaunchPolicy,
) -> tuple[str | None, int | None, int | None]:
    has_port = port is not None
    has_pid = pid is not None
    if has_port == has_pid:
        raise SecurityError("Provide exactly one of `port` or `pid` for debug_attach")
    if has_port:
        assert port is not None
        if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
            raise SecurityError("port must be an integer between 1 and 65535")
        raw_host = "127.0.0.1" if host is None else host
        if not isinstance(raw_host, str) or not raw_host.strip():
            raise SecurityError("host must be a non-empty string")
        _check_no_nul(raw_host, "host")
        clean_host = raw_host.strip()
        if any(ch.isspace() for ch in clean_host) or len(clean_host) > 253:
            raise SecurityError(f"invalid attach host: {host!r}")
        if not policy.allow_remote_attach and clean_host.lower() not in _LOOPBACK_HOSTS:
            raise SecurityError(
                f"Refusing to attach to non-loopback host {clean_host!r}. "
                "Restart glasspane with --allow-remote-attach (or "
                "GLASSPANE_ALLOW_REMOTE_ATTACH=1) to opt in."
            )
        return clean_host, port, None
    assert pid is not None
    if isinstance(pid, bool) or not isinstance(pid, int) or pid < 1:
        raise SecurityError("pid must be an integer >= 1")
    return None, None, pid


def validate_exception_filters(filters: list[str]) -> list[str]:
    if not isinstance(filters, list):
        raise SecurityError("filters must be a list of strings")
    if len(filters) > MAX_EXCEPTION_FILTERS:
        raise SecurityError(f"filters exceeds maximum count of {MAX_EXCEPTION_FILTERS}")
    seen: set[str] = set()
    cleaned: list[str] = []
    for idx, item in enumerate(filters):
        if not isinstance(item, str) or not item.strip():
            raise SecurityError(f"filters[{idx}] must be a non-empty string")
        _check_no_nul(item, f"filters[{idx}]")
        val = item.strip()
        if len(val) > 128:
            raise SecurityError(f"filters[{idx}] exceeds 128 characters")
        if val not in seen:
            seen.add(val)
            cleaned.append(val)
    return cleaned


def validate_timeout(value: float, field_name: str = "timeout_seconds") -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise SecurityError(f"{field_name} must be a number")
    timeout = float(value)
    if not math.isfinite(timeout) or timeout < MIN_TIMEOUT or timeout > MAX_TIMEOUT:
        raise SecurityError(f"{field_name} must be between {MIN_TIMEOUT} and {MAX_TIMEOUT} seconds")
    return timeout


def validate_program_and_cwd(
    program: str,
    cwd: str | None,
    policy: LaunchPolicy,
) -> tuple[Path, Path]:
    if not isinstance(program, str) or not program.strip():
        raise SecurityError("program must be a non-empty path")
    _check_no_nul(program, "program")
    try:
        resolved_program = Path(program).expanduser().resolve(strict=True)
    except (FileNotFoundError, OSError) as exc:
        raise SecurityError(f"program does not exist or cannot be resolved: {program!r}") from exc

    try:
        mode = os.stat(resolved_program).st_mode
    except OSError as exc:
        raise SecurityError(f"cannot stat program {resolved_program}: {exc}") from exc
    if not stat.S_ISREG(mode):
        raise SecurityError(f"program must be a regular file: {resolved_program}")

    _check_within_allowed_roots(resolved_program, policy, "program")

    if cwd is None:
        resolved_cwd = resolved_program.parent
    else:
        if not isinstance(cwd, str) or not cwd.strip():
            raise SecurityError("cwd must be a non-empty directory path when provided")
        _check_no_nul(cwd, "cwd")
        try:
            resolved_cwd = Path(cwd).expanduser().resolve(strict=True)
        except (FileNotFoundError, OSError) as exc:
            raise SecurityError(f"cwd does not exist or cannot be resolved: {cwd!r}") from exc

    try:
        cwd_mode = os.stat(resolved_cwd).st_mode
    except OSError as exc:
        raise SecurityError(f"cannot stat cwd {resolved_cwd}: {exc}") from exc
    if not stat.S_ISDIR(cwd_mode):
        raise SecurityError(f"cwd must be a directory: {resolved_cwd}")

    _check_within_allowed_roots(resolved_cwd, policy, "cwd")
    return resolved_program, resolved_cwd


def validate_source_file(file: str, policy: LaunchPolicy) -> Path:
    if not isinstance(file, str) or not file.strip():
        raise SecurityError("file must be a non-empty path")
    _check_no_nul(file, "file")
    resolved = Path(file).expanduser().resolve(strict=False)
    _check_within_allowed_roots(resolved, policy, "file")
    return resolved


def validate_line(line: int) -> int:
    if isinstance(line, bool) or not isinstance(line, int) or line < 1:
        raise SecurityError("line must be an integer >= 1")
    return line


def validate_args(args: list[str] | None) -> list[str]:
    if args is None:
        return []
    if not isinstance(args, list):
        raise SecurityError("args must be a list of strings")
    if len(args) > MAX_ARGS:
        raise SecurityError(f"args exceeds maximum count of {MAX_ARGS}")
    validated: list[str] = []
    for idx, item in enumerate(args):
        if not isinstance(item, str):
            raise SecurityError(f"args[{idx}] must be a string")
        _check_no_nul(item, f"args[{idx}]")
        if len(item.encode("utf-8", errors="replace")) > MAX_ARG_BYTES:
            raise SecurityError(f"args[{idx}] exceeds {MAX_ARG_BYTES} bytes")
        validated.append(item)
    return validated


def validate_env(env: dict[str, str] | None) -> dict[str, str]:
    if env is None:
        return {}
    if not isinstance(env, dict):
        raise SecurityError("env must be a dict mapping string keys to string values")
    if len(env) > MAX_ENV_ENTRIES:
        raise SecurityError(f"env exceeds maximum entry count of {MAX_ENV_ENTRIES}")
    validated: dict[str, str] = {}
    for key, value in env.items():
        if not isinstance(key, str) or not key:
            raise SecurityError("env keys must be non-empty strings")
        if "=" in key or "\x00" in key:
            raise SecurityError(f"invalid env key: {key!r}")
        if not isinstance(value, str):
            raise SecurityError(f"env value for {key!r} must be a string")
        _check_no_nul(value, f"env[{key!r}]")
        if len(value.encode("utf-8", errors="replace")) > MAX_ENV_VALUE_BYTES:
            raise SecurityError(f"env[{key!r}] exceeds {MAX_ENV_VALUE_BYTES} bytes")
        validated[key] = value
    return validated


def validate_evaluate_request(
    expression: str,
    context: str,
    policy: LaunchPolicy,
) -> tuple[str, str]:
    if not isinstance(expression, str) or not expression.strip():
        raise SecurityError("expression must be a non-empty string")
    _check_no_nul(expression, "expression")
    if len(expression) > MAX_EXPRESSION_CHARS:
        raise SecurityError(f"expression exceeds {MAX_EXPRESSION_CHARS} characters")
    if context not in ALLOWED_EVALUATE_CONTEXTS:
        allowed = ", ".join(ALLOWED_EVALUATE_CONTEXTS)
        raise SecurityError(f"context must be one of: {allowed}")
    if context == "repl" and not policy.allow_repl_evaluate:
        raise SecurityError(
            "context='repl' allows arbitrary statement execution and is disabled by "
            "default. Use context='watch' for expression inspection, or restart "
            "glasspane with --allow-repl (or GLASSPANE_ALLOW_REPL=1) to opt in."
        )
    return expression, context
