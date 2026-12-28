"""Unit tests for security policy, input validation, and CLI config helpers."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from glasspane.adapters import (
    AdapterError,
    create_adapter,
    detect_project_python,
    infer_adapter,
)
from glasspane.security import (
    BoundedOutputBuffer,
    LaunchPolicy,
    SecurityError,
    validate_args,
    validate_attach_target,
    validate_breakpoint_specs,
    validate_condition,
    validate_env,
    validate_evaluate_request,
    validate_exception_filters,
    validate_launch_target,
    validate_line,
    validate_module,
    validate_program_and_cwd,
    validate_python_executable,
    validate_source_file,
    validate_timeout,
)
from glasspane.server import _format_doctor_report, build_mcp_config


def test_validate_program_and_cwd_enforces_allowed_roots_and_symlinks(tmp_path: Path):
    allowed = tmp_path / "workspace"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()

    ok_script = allowed / "app.py"
    ok_script.write_text("print('ok')\n", encoding="utf-8")
    secret = outside / "secret.py"
    secret.write_text("print('no')\n", encoding="utf-8")
    escape_link = allowed / "escape.py"
    escape_link.symlink_to(secret)

    policy = LaunchPolicy(allowed_roots=(allowed,))
    resolved_prog, resolved_cwd = validate_program_and_cwd(str(ok_script), None, policy)
    assert resolved_prog == ok_script.resolve()
    assert resolved_cwd == allowed.resolve()

    with pytest.raises(SecurityError, match="outside allowed roots"):
        validate_program_and_cwd(str(secret), None, policy)

    with pytest.raises(SecurityError, match="outside allowed roots"):
        validate_program_and_cwd(str(escape_link), None, policy)

    with pytest.raises(SecurityError, match="outside allowed roots"):
        validate_program_and_cwd(str(ok_script), str(outside), policy)

    with pytest.raises(SecurityError, match="regular file"):
        validate_program_and_cwd(str(allowed), None, policy)

    with pytest.raises(SecurityError, match="outside allowed roots"):
        validate_source_file(str(secret), policy)


def test_validate_env_args_line_timeout_and_evaluate():
    assert validate_args(["--flag", "value"]) == ["--flag", "value"]
    with pytest.raises(SecurityError, match="null bytes"):
        validate_args(["bad\x00arg"])

    assert validate_env({"FOO": "bar"}) == {"FOO": "bar"}
    with pytest.raises(SecurityError, match="invalid env key"):
        validate_env({"BAD=KEY": "1"})
    with pytest.raises(SecurityError, match="null bytes"):
        validate_env({"OK": "bad\x00val"})

    assert validate_line(1) == 1
    for bad_line in (0, -3, True):
        with pytest.raises(SecurityError):
            validate_line(bad_line)  # type: ignore[arg-type]

    assert validate_timeout(5.0) == 5.0
    for bad_timeout in (0.0, -1.0, 999.0, float("nan"), float("inf"), True):
        with pytest.raises(SecurityError):
            validate_timeout(bad_timeout)  # type: ignore[arg-type]

    policy = LaunchPolicy(allow_repl_evaluate=False)
    assert validate_evaluate_request("x + 1", "watch", policy) == ("x + 1", "watch")
    with pytest.raises(SecurityError, match="--allow-repl"):
        validate_evaluate_request("x = 1", "repl", policy)
    with pytest.raises(SecurityError, match="context must be one of"):
        validate_evaluate_request("x", "clipboard", policy)


def test_bounded_output_buffer_evicts_oldest_chunks():
    buf = BoundedOutputBuffer(max_bytes=10)
    buf.append("12345")
    buf.append("67890")
    assert buf.get_text() == "1234567890"
    assert buf.truncated is False
    buf.append("abc")
    assert buf.get_text() == "abc" or len(buf.get_text().encode("utf-8")) <= 10
    assert buf.truncated is True


def test_create_adapter_rejects_unknown_name():
    with pytest.raises(AdapterError, match="Unsupported adapter"):
        create_adapter("unknown-debugger")


def test_build_mcp_config_emits_valid_client_snippets(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()

    claude = build_mcp_config(
        "claude-code",
        python_executable="/usr/bin/python3",
        allowed_roots=[str(root)],
    )
    assert claude.startswith("claude mcp add glasspane -- ")
    assert "--allowed-root" in claude

    codex = build_mcp_config(
        "codex",
        python_executable="/usr/bin/python3",
        allowed_roots=[str(root)],
        allow_repl=True,
    )
    assert "[mcp_servers.glasspane]" in codex
    assert "--allow-repl" in codex

    cursor = json.loads(
        build_mcp_config("cursor", python_executable="/usr/bin/python3", allowed_roots=[str(root)])
    )
    assert cursor["mcpServers"]["glasspane"]["command"] == "/usr/bin/python3"

    warp = json.loads(build_mcp_config("warp", python_executable="/usr/bin/python3"))
    assert "glasspane" in warp

    with pytest.raises(ValueError, match="Unsupported client"):
        build_mcp_config("nope")


def test_doctor_report_is_honest_about_planned_adapters():
    report = _format_doctor_report()
    assert "debugpy:" in report
    assert "node:" in report
    assert "lldb-dap:" in report
    assert "delve:" in report


def test_validate_module_and_launch_target(tmp_path: Path):
    assert validate_module("pytest") == "pytest"
    assert validate_module("pkg.sub.mod") == "pkg.sub.mod"
    for bad in ("", "   ", "-c", "a b", "pkg/mod", "pkg..mod", "bad\x00mod"):
        with pytest.raises(SecurityError):
            validate_module(bad)

    script = tmp_path / "app.py"
    script.write_text("print('ok')\n", encoding="utf-8")
    policy = LaunchPolicy(allowed_roots=(tmp_path,))

    prog, mod, cwd = validate_launch_target(str(script), None, None, policy)
    assert prog == script.resolve()
    assert mod is None
    assert cwd == tmp_path.resolve()

    prog2, mod2, cwd2 = validate_launch_target(None, "pytest", str(tmp_path), policy)
    assert prog2 is None
    assert mod2 == "pytest"
    assert cwd2 == tmp_path.resolve()

    with pytest.raises(SecurityError, match="exactly one"):
        validate_launch_target(None, None, None, policy)
    with pytest.raises(SecurityError, match="exactly one"):
        validate_launch_target(str(script), "pytest", None, policy)


def test_validate_python_executable_preserves_venv_symlink(tmp_path: Path):
    real_py = tmp_path / "base_python"
    real_py.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    real_py.chmod(real_py.stat().st_mode | stat.S_IEXEC)

    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    venv_py = venv_bin / "python"
    venv_py.symlink_to(real_py)

    validated = validate_python_executable(str(venv_py))
    assert validated == os.path.abspath(str(venv_py))
    assert ".venv/bin/python" in validated

    detected = detect_project_python(tmp_path)
    assert detected == os.path.abspath(str(venv_py))

    with pytest.raises(SecurityError):
        validate_python_executable(str(tmp_path / "missing_python"))
    with pytest.raises(SecurityError, match="regular file"):
        validate_python_executable(str(tmp_path))


def test_validate_condition_breakpoints_and_exception_filters(tmp_path: Path):
    assert validate_condition(None) is None
    assert validate_condition("   ") is None
    assert validate_condition("x > 3") == "x > 3"
    with pytest.raises(SecurityError, match="null bytes"):
        validate_condition("x\x00y")

    policy = LaunchPolicy(allowed_roots=(tmp_path,))
    ok = tmp_path / "a.py"
    ok.write_text("x = 1\n", encoding="utf-8")
    specs = validate_breakpoint_specs(
        [
            {
                "file": str(ok),
                "line": 1,
                "condition": "x == 1",
                "hit_condition": "2",
                "log_message": "x={x}",
            }
        ],
        policy,
    )
    assert specs == [
        {
            "file": str(ok.resolve()),
            "line": 1,
            "condition": "x == 1",
            "hit_condition": "2",
            "log_message": "x={x}",
        }
    ]
    with pytest.raises(SecurityError, match="include 'file' and 'line'"):
        validate_breakpoint_specs([{"file": str(ok)}], policy)

    assert validate_exception_filters(["uncaught", "raised", "uncaught"]) == [
        "uncaught",
        "raised",
    ]
    with pytest.raises(SecurityError):
        validate_exception_filters([""])


def test_infer_adapter(tmp_path: Path):
    assert infer_adapter(None, "pytest") == "debugpy"
    assert infer_adapter(str(tmp_path / "script.py")) == "debugpy"
    assert infer_adapter(str(tmp_path / "app.js")) == "node"
    assert infer_adapter(str(tmp_path / "app.mjs")) == "node"
    assert infer_adapter(str(tmp_path / "app.ts")) == "node"
    assert infer_adapter(str(tmp_path / "app.mts")) == "node"
    assert infer_adapter(str(tmp_path / "main.go")) == "delve"

    shebang_py = tmp_path / "tool"
    shebang_py.write_bytes(b"#!/usr/bin/env python3\nprint(1)\n")
    assert infer_adapter(str(shebang_py)) == "debugpy"

    shebang_node = tmp_path / "cli"
    shebang_node.write_bytes(b"#!/usr/bin/env node\nconsole.log(1)\n")
    assert infer_adapter(str(shebang_node)) == "node"

    elf_bin = tmp_path / "app_elf"
    elf_bin.write_bytes(b"\x7fELF" + b"\x00" * 32)
    assert infer_adapter(str(elf_bin)) == "lldb-dap"

    macho_bin = tmp_path / "app_macho"
    macho_bin.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 32)
    assert infer_adapter(str(macho_bin)) == "lldb-dap"

    unknown = tmp_path / "data.txt"
    unknown.write_text("just text\n", encoding="utf-8")
    with pytest.raises(AdapterError, match="Could not infer"):
        infer_adapter(str(unknown))
    with pytest.raises(AdapterError, match="Cannot infer"):
        infer_adapter(None, None)


def test_validate_attach_target():
    local_policy = LaunchPolicy(allow_remote_attach=False)
    assert validate_attach_target("127.0.0.1", 5678, None, local_policy) == (
        "127.0.0.1",
        5678,
        None,
    )
    assert validate_attach_target("localhost", 5678, None, local_policy) == (
        "localhost",
        5678,
        None,
    )
    assert validate_attach_target(None, None, 1234, local_policy) == (None, None, 1234)

    with pytest.raises(SecurityError, match="--allow-remote-attach"):
        validate_attach_target("10.0.0.5", 5678, None, local_policy)

    remote_policy = LaunchPolicy(allow_remote_attach=True)
    assert validate_attach_target("10.0.0.5", 5678, None, remote_policy) == (
        "10.0.0.5",
        5678,
        None,
    )

    with pytest.raises(SecurityError, match="exactly one"):
        validate_attach_target("127.0.0.1", 5678, 1234, local_policy)
    with pytest.raises(SecurityError, match="exactly one"):
        validate_attach_target("127.0.0.1", None, None, local_policy)
    with pytest.raises(SecurityError, match="port"):
        validate_attach_target("127.0.0.1", 70000, None, local_policy)
    with pytest.raises(SecurityError, match="pid"):
        validate_attach_target(None, None, 0, local_policy)
