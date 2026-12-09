"""Hybrid execution engine: fast in-process lane + zero-pickle subprocess.Popen worker pool."""

from cobra_mcp.executor.router import HybridExecutor

__all__ = ["HybridExecutor"]
