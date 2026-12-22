"""Security boundaries, input validation, and bounded buffers for glasspane."""

from __future__ import annotations

import math
import os
import stat
from collections import deque
from dataclasses import dataclass
from pathlib import Path

DEFAULT_REQUEST_TIMEOUT = 30.0
MIN_TIMEOUT = 0.1
MAX_TIMEOUT = 300.0
DEFAULT_MAX_OUTPUT_BYTES = 1_048_576  # 1 MiB per stream
MAX_ENV_ENTRIES = 256
MAX_ENV_VALUE_BYTES = 32 * 1024
MAX_ARGS = 1024
MAX_ARG_BYTES = 32 * 1024
MAX_EXPRESSION_CHARS = 16_384
ALLOWED_EVALUATE_CONTEXTS = ("watch", "hover", "repl")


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
        return cls(
            allowed_roots=allowed_roots,
            request_timeout=timeout,
            max_output_bytes=max_output,
            allow_repl_evaluate=allow_repl,
        )


def _check_no_nul(value: str, field_name: str) -> None:
    if "\x00" in value:
        raise SecurityError(f"{field_name} must not contain null bytes")


def _check_within_allowed_roots(path: Path, policy: LaunchPolicy, field_name: str) -> None:
    if policy.allowed_roots is None:
        return
    if not any(path.is_relative_to(root) for root in policy.allowed_roots):
        roots = ", ".join(str(r) for r in policy.allowed_roots)
        raise SecurityError(f"{field_name} ({path}) is outside allowed roots: {roots}")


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
