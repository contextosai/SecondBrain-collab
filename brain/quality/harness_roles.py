"""Deterministic review-role scanners for the operating harness."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from .harness_matchers import built_in_matcher_registry, candidates_to_findings
from .harness_models import HarnessFinding, HarnessReviewRole
from .harness_repo import HarnessRepoSignals
from .harness_utils import (
    python_string_list,
    stable_id,
    typescript_set_strings,
)


class HarnessRoleReviewer:
    """Run one offline review role over a bounded file set."""

    def __init__(self, *, repo: HarnessRepoSignals) -> None:
        self.repo = repo
        self.matchers = built_in_matcher_registry()

    def review(
        self,
        *,
        role: HarnessReviewRole,
        target_files: Sequence[Path],
        changed_files: list[str],
        max_file_lines: int,
    ) -> list[HarnessFinding]:
        if role == "reliability":
            return self._reliability_findings(target_files)
        if role == "security-policy":
            return self._security_findings(target_files)
        if role == "runtime-contract":
            findings = self._stream_contract_findings()
            findings.extend(
                self._registry_findings(
                    target_files,
                    matcher_ids=["harness.runtime.uncapped-agent-loop"],
                )
            )
            oversized = self.repo.oversized_files(target_files, max_file_lines=max_file_lines)
            findings.extend(_oversized_findings(oversized))
            return findings
        if role == "frontend-ux":
            return self._frontend_findings(target_files)
        if role == "docs-help":
            return self._docs_help_findings(changed_files)
        if role == "test-strategy":
            return self._test_strategy_findings(changed_files)
        return []

    def _reliability_findings(self, files: Sequence[Path]) -> list[HarnessFinding]:
        matcher_ids = [
            "harness.reliability.subprocess-timeout",
            "harness.reliability.http-timeout",
            "harness.reliability.bridge-timeout",
        ]
        return self._registry_findings(files, matcher_ids=matcher_ids)

    def _security_findings(self, files: Sequence[Path]) -> list[HarnessFinding]:
        matcher_ids = [
            "harness.security.risky-execution",
            "harness.security.prompt-secret-leak",
            "harness.security.prompt-context-interpolation",
            "harness.security.side-effect-tool-handler",
            "harness.security.file-write-boundary",
        ]
        return self._registry_findings(files, matcher_ids=matcher_ids)

    def _stream_contract_findings(self) -> list[HarnessFinding]:
        server_path = self.repo.repo_root / "brain" / "serve" / "chat_runtime.py"
        client_path = self.repo.repo_root / "serve-ui" / "src" / "lib" / "chat.ts"
        server_events = python_string_list(server_path, "STREAM_EVENT_TYPES")
        client_events = typescript_set_strings(client_path, "HANDLED_EVENT_TYPES")
        missing_in_client = sorted(server_events - client_events)
        extra_in_client = sorted(client_events - server_events)
        if not missing_in_client and not extra_in_client:
            return []
        evidence = {
            "server_path": self.repo.rel_path(server_path),
            "client_path": self.repo.rel_path(client_path),
            "missing_in_client": missing_in_client,
            "extra_in_client": extra_in_client,
        }
        return [
            HarnessFinding(
                id="harness:stream-contract-drift",
                severity="critical" if missing_in_client else "warning",
                surface="serve-ui-stream",
                role="runtime-contract",
                title="Chat stream event contract drift",
                evidence=evidence,
                fix_hint=(
                    "Keep `STREAM_EVENT_TYPES`, `HANDLED_EVENT_TYPES`, the reducer, and UI rendering "  # noqa: E501
                    "in the same diff."
                ),
                gate="BLOCK" if missing_in_client else "HITL",
            )
        ]

    def _frontend_findings(self, files: Sequence[Path]) -> list[HarnessFinding]:
        return self._registry_findings(
            files,
            matcher_ids=["harness.frontend.gradient-heavy-style"],
        )

    def _registry_findings(
        self,
        files: Sequence[Path],
        *,
        matcher_ids: Sequence[str],
    ) -> list[HarnessFinding]:
        candidates = []
        for path in files:
            if not self.repo.is_source_file(path):
                continue
            candidates.extend(
                self.matchers.scan_file(path, self.repo.rel_path(path), matcher_ids=matcher_ids)
            )
        return candidates_to_findings(candidates)

    @staticmethod
    def _docs_help_findings(changed_files: list[str]) -> list[HarnessFinding]:
        if not changed_files:
            return []
        cli_changed = [
            path
            for path in changed_files
            if path.startswith("brain/cli/") or path.startswith("brain/ui_schema/")
        ]
        docs_changed = [
            path
            for path in changed_files
            if path.startswith("docs/") or path == "brain/ui_schema/cli_schema.json"
        ]
        if not cli_changed or docs_changed:
            return []
        return [
            HarnessFinding(
                id="harness:docs-help:cli-drift",
                severity="warning",
                surface="docs",
                role="docs-help",
                title="CLI surface changed without docs or UI schema update",
                evidence={
                    "changed_cli_files": cli_changed,
                    "changed_docs_or_schema_files": docs_changed,
                },
                fix_hint=(
                    "Update docs/help references and regenerate `brain/ui_schema/cli_schema.json` "
                    "with `sb ui-schema --write-default`."
                ),
                gate="HITL",
            )
        ]

    @staticmethod
    def _test_strategy_findings(changed_files: list[str]) -> list[HarnessFinding]:
        if not changed_files:
            return []
        source_changed = [
            path
            for path in changed_files
            if path.startswith("brain/") and not path.startswith("brain/serve/static/")
        ]
        tests_changed = [path for path in changed_files if path.startswith("tests/")]
        if not source_changed or tests_changed:
            return []
        return [
            HarnessFinding(
                id="harness:test-strategy:missing-focused-test",
                severity="warning",
                surface="tests",
                role="test-strategy",
                title="Source change has no focused test change",
                evidence={
                    "changed_source_files": source_changed,
                    "changed_test_files": tests_changed,
                },
                fix_hint="Add or update the smallest unit/contract test near the changed behavior.",
                gate="HITL",
            )
        ]


def _oversized_findings(oversized: list[dict]) -> list[HarnessFinding]:
    return [
        HarnessFinding(
            id=stable_id("harness:oversized", str(item.get("path"))),
            severity="warning",
            surface="codebase",
            role="runtime-contract",
            title=f"Agent-hostile file size: {item.get('path')}",
            evidence=item,
            fix_hint=(
                "Split the file around stable ownership boundaries or add focused local rules/tests "  # noqa: E501
                "so agents can work in smaller contexts."
            ),
            gate="HITL",
        )
        for item in oversized[:50]
    ]
