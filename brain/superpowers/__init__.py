"""Superpowers — bridges to external agentic CLIs (claude, codex).

Each bridge injects SecondBrain vault context into the external tool so it
has full domain awareness of your knowledge, decisions, and open loops.

Usage:
    from brain.superpowers import ClaudeBridge, CodexBridge, BridgeResult

    bridge = ClaudeBridge()
    result = bridge.run("summarize all open loops", context_preamble=my_ctx)
"""

from brain.superpowers.claude_bridge import BridgeResult, ClaudeBridge
from brain.superpowers.codex_bridge import CodexBridge

__all__ = ["BridgeResult", "ClaudeBridge", "CodexBridge"]
