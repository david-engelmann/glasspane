"""Unit tests for the FastMCP tool surface, annotations, and error handling."""

from __future__ import annotations

from pathlib import Path

from glasspane import server
from glasspane.security import LaunchPolicy


async def test_mcp_tools_have_annotations_and_side_effect_warnings():
    tools = await server.mcp.list_tools()
    by_name = {t.name: t for t in tools}

    expected_tools = {
        "debug_launch",
        "debug_attach",
        "debug_set_breakpoint",
        "debug_set_exception_breakpoints",
        "debug_exception_info",
        "debug_remove_breakpoint",
        "debug_clear_breakpoints",
        "debug_list_breakpoints",
        "debug_wait_for_stop",
        "debug_continue",
        "debug_step_over",
        "debug_step_in",
        "debug_step_out",
        "debug_inspect",
        "debug_get_output",
        "debug_pause",
        "debug_evaluate",
        "debug_stack_trace",
        "debug_scopes",
        "debug_variables",
        "debug_threads",
        "debug_terminate",
    }
    assert expected_tools.issubset(by_name.keys())
    assert len(expected_tools) == 22

    prompts = await server.mcp.list_prompts()
    prompt_names = {p.name for p in prompts}
    assert {"debug_failing_test", "diagnose_exception", "trace_without_editing"}.issubset(
        prompt_names
    )

    for name in expected_tools:
        assert by_name[name].annotations is not None, f"missing annotations on {name}"

    assert by_name["debug_evaluate"].annotations.destructiveHint is True  # type: ignore[union-attr]
    assert "side effects" in (by_name["debug_evaluate"].description or "").lower()
    assert by_name["debug_launch"].annotations.destructiveHint is True  # type: ignore[union-attr]
    assert by_name["debug_stack_trace"].annotations.readOnlyHint is True  # type: ignore[union-attr]
    assert by_name["debug_scopes"].annotations.readOnlyHint is True  # type: ignore[union-attr]
    assert by_name["debug_variables"].annotations.readOnlyHint is True  # type: ignore[union-attr]
    assert by_name["debug_inspect"].annotations.readOnlyHint is True  # type: ignore[union-attr]
    assert by_name["debug_get_output"].annotations.readOnlyHint is True  # type: ignore[union-attr]
    assert by_name["debug_exception_info"].annotations.readOnlyHint is True  # type: ignore[union-attr]


async def test_server_returns_clean_errors_without_active_session():
    await server._shutdown_active_session()
    res = await server.debug_evaluate("1 + 1")
    assert res["error"] == "NoActiveSessionError"

    res_out = await server.debug_get_output()
    assert res_out["error"] == "NoActiveSessionError"

    res_bad_adapter = await server.debug_launch("/nonexistent.py", adapter="imaginary")
    assert res_bad_adapter["error"] == "AdapterError"

    res_auto_fail = await server.debug_launch("/nonexistent.unknownext", adapter="auto")
    assert res_auto_fail["error"] == "AdapterError"

    state = await server.resource_session_state()
    assert "no_session" in state


async def test_server_enforces_allowed_root_policy(tmp_path: Path):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    script = outside / "target.py"
    script.write_text("print('hi')\n", encoding="utf-8")

    previous = server.get_policy()
    server.configure_policy(LaunchPolicy(allowed_roots=(allowed,)))
    try:
        res = await server.debug_launch(str(script))
        assert res["error"] == "SecurityError"
        assert "outside allowed roots" in res["message"]
    finally:
        server.configure_policy(previous)
