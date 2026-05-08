"""Language-specific spawn logic for DAP servers.

Each adapter knows how to start a debugger for its language and produces a
`(process, reader, writer)` triple ready to feed into a `DAPClient`.
"""

from .base import Adapter, AdapterError, AdapterSession
from .debugpy_adapter import DebugpyAdapter

__all__ = ["Adapter", "AdapterError", "AdapterSession", "DebugpyAdapter"]
