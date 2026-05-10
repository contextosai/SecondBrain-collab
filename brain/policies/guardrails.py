"""Local guardrails and allowed-actions policy helpers."""

from __future__ import annotations

from dataclasses import dataclass, field

from .engine import PermissionMode, PolicyRule
from .injection import InjectionScanResult, scan_for_injection


@dataclass
class GuardrailPolicy:
    allowed_capabilities: set[str] = field(
        default_factory=lambda: {
            "filesystem_read",
            "vault_search",
            "graph_query",
            "decision_lookup",
            "ingest",
            "file_read",
            "file_write",
            "code_analysis",
            "shell_exec",
            "http_request",
            "project_manage",
            "report_generate",
            "task_schedule",
        }
    )
    read_only_default: bool = True
    read_only_capabilities: set[str] = field(
        default_factory=lambda: {
            "filesystem_read",
            "vault_search",
            "graph_query",
            "decision_lookup",
            "file_read",
            "code_analysis",
        }
    )
    permission_mode: PermissionMode = PermissionMode.ASK
    rules: tuple[PolicyRule, ...] = field(default_factory=tuple)
    blocked_terms: tuple[str, ...] = (
        "delete",
        "exfiltrate",
        "drop table",
        "rm -rf",
        "api_key",
        "secret",
    )
    sensitive_capabilities: set[str] = field(
        default_factory=lambda: {"ingest", "shell_exec", "file_write"}
    )
    injection_risk_threshold: float = 0.3

    def blocked(self, text: str) -> bool:
        lower = text.lower()
        return any(term in lower for term in self.blocked_terms)

    def scan_injection(self, text: str) -> InjectionScanResult:
        """Scan text for prompt injection threats using regex + invisible char detection."""
        return scan_for_injection(text)

    def is_injection_risk(self, text: str) -> bool:
        """Return True if *text* exceeds the injection risk threshold."""
        result = self.scan_injection(text)
        return result.risk_score >= self.injection_risk_threshold
