"""Tool permission policies for the kernel tooling layer.

A ToolPolicy encodes governance rules that the ToolExecutor evaluates
before dispatching any tool call.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from brain.kernel.contracts import SafetyClass, ToolSpec


class PolicyAction(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class PolicyDecision:
    """Outcome of a policy evaluation."""

    def __init__(
        self,
        action: PolicyAction,
        reason: str = "",
        gate_id: str = "",
    ) -> None:
        self.action = action
        self.reason = reason
        self.gate_id = gate_id

    @property
    def allowed(self) -> bool:
        return self.action == PolicyAction.ALLOW

    def __repr__(self) -> str:
        return f"PolicyDecision(action={self.action.value}, reason={self.reason!r})"


class ToolPolicy:
    """Governance policy for tool execution.

    Evaluated synchronously before each tool call.  The policy combines:
      - safety-mode restrictions (safe/strict → read-only only)
      - per-agent allowlists
      - blocked tool IDs (e.g. from policies bundle)
      - network-call restrictions
    """

    def __init__(
        self,
        *,
        safety_mode: str = "normal",
        blocked_tools: set[str] | None = None,
        allowed_tools: set[str] | None = None,  # None = all allowed
        approved_tools: set[str] | None = None,
        network_allowed: bool = True,
    ) -> None:
        self._safety_mode = safety_mode
        self._blocked = blocked_tools or set()
        self._allowed = allowed_tools  # None = no restriction
        self._approved = approved_tools or set()
        self._network_allowed = network_allowed

    def evaluate(
        self,
        spec: ToolSpec,
        agent_name: str,
        args: dict[str, Any],
    ) -> PolicyDecision:
        """Evaluate whether *agent_name* may call *spec* with *args*.

        Returns a PolicyDecision.  The caller should check `.allowed`.
        """
        # 1. Blocked tool list
        if spec.tool_id in self._blocked:
            return PolicyDecision(
                PolicyAction.DENY,
                reason=f"Tool {spec.tool_id!r} is on the blocked list.",
            )

        # 2. Explicit allowlist
        if self._allowed is not None and spec.tool_id not in self._allowed:
            return PolicyDecision(
                PolicyAction.DENY,
                reason=f"Tool {spec.tool_id!r} is not in the allowed set for this policy.",
            )

        # 3. Agent-level allowlist on the spec
        if not spec.is_allowed_for_agent(agent_name):
            return PolicyDecision(
                PolicyAction.DENY,
                reason=(f"Agent {agent_name!r} is not allowlisted for tool {spec.tool_id!r}."),
            )

        # 4. Safety mode restrictions
        if self._safety_mode in ("safe", "strict"):
            if spec.safety_class != SafetyClass.READ_ONLY:
                return PolicyDecision(
                    PolicyAction.DENY,
                    reason=(
                        f"Tool {spec.tool_id!r} has safety_class={spec.safety_class.value}; "
                        f"only read_only tools are permitted in {self._safety_mode} mode."
                    ),
                )

        # 5. Network restriction
        if not self._network_allowed and spec.safety_class == SafetyClass.NETWORK:
            return PolicyDecision(
                PolicyAction.DENY,
                reason=f"Network tools are disabled; tool {spec.tool_id!r} requires network.",
            )

        # 6. Explicit approval override. Approval can bypass the destructive
        # gate in normal mode, but not safe/strict or network-disabled policy
        # ceilings checked above.
        if spec.tool_id in self._approved:
            return PolicyDecision(
                PolicyAction.ALLOW,
                reason=f"Tool {spec.tool_id!r} is allowed by an explicit approval override.",
                gate_id=f"approval:{spec.tool_id}",
            )

        # 7. Destructive tools always require approval
        if spec.safety_class == SafetyClass.DESTRUCTIVE:
            return PolicyDecision(
                PolicyAction.REQUIRE_APPROVAL,
                reason=f"Tool {spec.tool_id!r} is destructive and requires human approval.",
                gate_id=f"approval:{spec.tool_id}",
            )

        return PolicyDecision(PolicyAction.ALLOW)

    @classmethod
    def safe_mode(cls, agent_name: str = "") -> "ToolPolicy":
        """Create a safe-mode policy (read-only, no network)."""
        return cls(safety_mode="safe", network_allowed=False)

    @classmethod
    def strict_mode(cls) -> "ToolPolicy":
        """Create the strictest policy."""
        return cls(safety_mode="strict", network_allowed=False)

    @classmethod
    def normal(
        cls,
        *,
        blocked_tools: set[str] | None = None,
        allowed_tools: set[str] | None = None,
        approved_tools: set[str] | None = None,
    ) -> "ToolPolicy":
        """Standard policy with optional block/allow lists."""
        return cls(
            safety_mode="normal",
            blocked_tools=blocked_tools,
            allowed_tools=allowed_tools,
            approved_tools=approved_tools,
        )
