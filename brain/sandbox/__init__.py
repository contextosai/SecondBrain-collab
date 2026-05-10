"""Sandboxed code execution for LLM-generated code."""

from brain.sandbox.models import SandboxResult
from brain.sandbox.router import get_sandbox

__all__ = ["SandboxResult", "get_sandbox"]
