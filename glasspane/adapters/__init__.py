"""Language-specific spawn logic for DAP servers.

Each adapter knows how to start a debugger for its runtime and produces an
`AdapterSession` ready to feed into a `DAPClient`.
"""

from __future__ import annotations

import shutil
import sys
from typing import Any

from .base import (
    Adapter,
    AdapterError,
    AdapterSession,
    cancel_tasks,
    drain_stream,
    terminate_process_group,
)
from .debugpy_adapter import DebugpyAdapter, debugpy_installed
from .delve_adapter import DelveAdapter, find_dlv
from .lldb_dap_adapter import LldbDapAdapter, find_lldb_dap

SUPPORTED_ADAPTERS: tuple[str, ...] = ("debugpy", "lldb-dap", "delve")


def create_adapter(name: str) -> Adapter:
    """Instantiate a supported adapter by short name."""
    normalized = name.strip().lower()
    if normalized == "debugpy":
        return DebugpyAdapter()
    if normalized in {"lldb-dap", "lldb"}:
        return LldbDapAdapter()
    if normalized in {"delve", "dlv"}:
        return DelveAdapter()
    supported = ", ".join(SUPPORTED_ADAPTERS)
    raise AdapterError(f"Unsupported adapter {name!r}. Supported adapters: {supported}")


def list_adapter_status() -> list[dict[str, Any]]:
    """Report factual local availability of shipped and planned DAP adapters."""
    lldb_path = find_lldb_dap()
    dlv_path = find_dlv()
    js_debug_path = shutil.which("js-debug-adapter") or shutil.which("vscode-js-debug")
    return [
        {
            "adapter": "debugpy",
            "languages": "Python",
            "implemented": True,
            "available": debugpy_installed(),
            "executable": sys.executable if debugpy_installed() else None,
            "status": "verified",
        },
        {
            "adapter": "lldb-dap",
            "languages": "C / C++ / Rust (native debug binaries)",
            "implemented": True,
            "available": lldb_path is not None,
            "executable": lldb_path,
            "status": "verified (C); untested (Rust)",
        },
        {
            "adapter": "delve",
            "languages": "Go",
            "implemented": True,
            "available": dlv_path is not None,
            "executable": dlv_path,
            "status": "verified",
        },
        {
            "adapter": "vscode-js-debug",
            "languages": "JavaScript / TypeScript / Node.js",
            "implemented": False,
            "available": js_debug_path is not None,
            "executable": js_debug_path,
            "status": "planned (not implemented)",
        },
    ]


__all__ = [
    "Adapter",
    "AdapterError",
    "AdapterSession",
    "DebugpyAdapter",
    "DelveAdapter",
    "LldbDapAdapter",
    "SUPPORTED_ADAPTERS",
    "cancel_tasks",
    "create_adapter",
    "debugpy_installed",
    "drain_stream",
    "find_dlv",
    "find_lldb_dap",
    "list_adapter_status",
    "terminate_process_group",
]
