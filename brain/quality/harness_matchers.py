"""Matcher registry for deterministic quality-harness candidates."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .harness_models import HarnessCandidate, HarnessNoiseTier
from .harness_utils import read_lines, read_text, stable_id, window

CandidateFactory = Callable[[Path, str], list[HarnessCandidate]]

NOISE_TIER_ORDER: dict[HarnessNoiseTier, int] = {
    "precise": 0,
    "normal": 1,
    "noisy": 2,
}


@dataclass(frozen=True, slots=True)
class HarnessMatcher:
    """One deterministic matcher in the harness scanner registry."""

    matcher_id: str
    role: str
    surface: str
    noise_tier: HarnessNoiseTier
    suffixes: frozenset[str]
    factory: CandidateFactory

    def accepts(self, path: Path) -> bool:
        return path.suffix.lower() in self.suffixes

    def match(self, path: Path, rel_path: str) -> list[HarnessCandidate]:
        if not self.accepts(path):
            return []
        return self.factory(path, rel_path)


class HarnessMatcherRegistry:
    """Ordered collection of matchers keyed by matcher id."""

    def __init__(self, matchers: Sequence[HarnessMatcher] = ()) -> None:
        self._matchers: dict[str, HarnessMatcher] = {}
        for matcher in matchers:
            self.register(matcher)

    def register(self, matcher: HarnessMatcher) -> None:
        self._matchers[matcher.matcher_id] = matcher

    def get(self, matcher_id: str) -> HarnessMatcher | None:
        return self._matchers.get(matcher_id)

    def all(self) -> list[HarnessMatcher]:
        return sorted(
            self._matchers.values(),
            key=lambda item: (NOISE_TIER_ORDER[item.noise_tier], item.matcher_id),
        )

    def selected(self, matcher_ids: Sequence[str] | None = None) -> list[HarnessMatcher]:
        wanted = {item.strip() for item in matcher_ids or () if item.strip()}
        if not wanted:
            return self.all()
        return [matcher for matcher in self.all() if matcher.matcher_id in wanted]

    def scan_file(
        self,
        path: Path,
        rel_path: str,
        *,
        matcher_ids: Sequence[str] | None = None,
    ) -> list[HarnessCandidate]:
        candidates: list[HarnessCandidate] = []
        for matcher in self.selected(matcher_ids):
            candidates.extend(matcher.match(path, rel_path))
        candidates.sort(
            key=lambda item: (
                NOISE_TIER_ORDER[item.noise_tier],
                item.matcher_id,
                item.path,
                item.line or 0,
                item.candidate_id,
            )
        )
        return candidates


def built_in_matcher_registry() -> HarnessMatcherRegistry:
    return HarnessMatcherRegistry(
        [
            _matcher(
                "harness.reliability.subprocess-timeout",
                "reliability",
                "runtime",
                "precise",
                {".py"},
                _subprocess_timeout,
            ),
            _matcher(
                "harness.reliability.http-timeout",
                "reliability",
                "runtime",
                "precise",
                {".py"},
                _http_timeout,
            ),
            _matcher(
                "harness.security.risky-execution",
                "security-policy",
                "policy",
                "precise",
                {".py"},
                _risky_execution,
            ),
            _matcher(
                "harness.frontend.gradient-heavy-style",
                "frontend-ux",
                "frontend",
                "normal",
                {".tsx", ".ts", ".css"},
                _gradient_style,
            ),
            _matcher(
                "harness.runtime.uncapped-agent-loop",
                "runtime-contract",
                "agent-runtime",
                "normal",
                {".py", ".ts", ".tsx", ".js", ".jsx"},
                _uncapped_agent_loop,
            ),
            _matcher(
                "harness.security.prompt-secret-leak",
                "security-policy",
                "policy",
                "normal",
                {".py", ".ts", ".tsx", ".js", ".jsx", ".md"},
                _prompt_secret_leak,
            ),
            _matcher(
                "harness.security.prompt-context-interpolation",
                "security-policy",
                "prompting",
                "noisy",
                {".py", ".ts", ".tsx", ".js", ".jsx"},
                _prompt_context_interpolation,
            ),
            _matcher(
                "harness.security.side-effect-tool-handler",
                "security-policy",
                "integrations",
                "normal",
                {".py", ".ts", ".tsx", ".js", ".jsx"},
                _side_effect_tool_handler,
            ),
            _matcher(
                "harness.security.file-write-boundary",
                "security-policy",
                "filesystem",
                "normal",
                {".py", ".ts", ".tsx", ".js", ".jsx"},
                _file_write_boundary,
            ),
            _matcher(
                "harness.reliability.bridge-timeout",
                "reliability",
                "runtime",
                "precise",
                {".py", ".ts", ".tsx", ".js", ".jsx"},
                _bridge_timeout,
            ),
        ]
    )


def candidates_to_findings(candidates: Sequence[HarnessCandidate]) -> list:
    out = []
    seen: set[str] = set()
    for candidate in sorted(
        candidates,
        key=lambda item: (
            NOISE_TIER_ORDER[item.noise_tier],
            item.matcher_id,
            item.path,
            item.line or 0,
        ),
    ):
        key = candidate.finding_key()
        if key in seen:
            continue
        seen.add(key)
        out.append(candidate.to_finding())
    return out


def _matcher(
    matcher_id: str,
    role: str,
    surface: str,
    noise_tier: HarnessNoiseTier,
    suffixes: set[str],
    factory: CandidateFactory,
) -> HarnessMatcher:
    return HarnessMatcher(
        matcher_id=matcher_id,
        role=role,
        surface=surface,
        noise_tier=noise_tier,
        suffixes=frozenset(suffixes),
        factory=factory,
    )


def _candidate(
    *,
    candidate_id: str,
    matcher_id: str,
    role: str,
    surface: str,
    noise_tier: HarnessNoiseTier,
    path: str,
    line: int | None,
    title: str,
    pattern: str,
    fix_hint: str,
    severity: str = "warning",
    gate: str = "HITL",
    extra: dict | None = None,
) -> HarnessCandidate:
    evidence = {"path": path, "pattern": pattern}
    if line is not None:
        evidence["line"] = line
    if extra:
        evidence.update(extra)
    return HarnessCandidate(
        candidate_id=candidate_id,
        matcher_id=matcher_id,
        role=role,
        surface=surface,
        noise_tier=noise_tier,
        path=path,
        line=line,
        title=title,
        severity=severity,  # type: ignore[arg-type]
        evidence=evidence,
        fix_hint=fix_hint,
        gate=gate,  # type: ignore[arg-type]
    )


def _subprocess_timeout(path: Path, rel_path: str) -> list[HarnessCandidate]:
    matcher_id = "harness.reliability.subprocess-timeout"
    out: list[HarnessCandidate] = []
    lines = read_lines(path)
    for idx, line in enumerate(lines, start=1):
        if "subprocess.run(" not in line.strip() or "timeout=" in window(lines, idx):
            continue
        out.append(
            _candidate(
                candidate_id=stable_id("harness:reliability:subprocess", rel_path, str(idx)),
                matcher_id=matcher_id,
                role="reliability",
                surface="runtime",
                noise_tier="precise",
                path=rel_path,
                line=idx,
                title="Subprocess call has no explicit timeout",
                pattern="subprocess.run without timeout",
                fix_hint="Pass a bounded `timeout=` and return an agent-readable error on expiry.",
            )
        )
    return out


def _http_timeout(path: Path, rel_path: str) -> list[HarnessCandidate]:
    matcher_id = "harness.reliability.http-timeout"
    out: list[HarnessCandidate] = []
    lines = read_lines(path)
    for idx, line in enumerate(lines, start=1):
        if not re.search(r"\b(requests|httpx)\.", line.strip()):
            continue
        if "timeout=" in window(lines, idx):
            continue
        out.append(
            _candidate(
                candidate_id=stable_id("harness:reliability:http", rel_path, str(idx)),
                matcher_id=matcher_id,
                role="reliability",
                surface="runtime",
                noise_tier="precise",
                path=rel_path,
                line=idx,
                title="HTTP call has no explicit timeout",
                pattern="HTTP call without timeout",
                fix_hint="Pass an explicit timeout and include retry/fallback guidance in the error payload.",  # noqa: E501
            )
        )
    return out


def _risky_execution(path: Path, rel_path: str) -> list[HarnessCandidate]:
    matcher_id = "harness.security.risky-execution"
    risky_patterns = (
        (
            "shell=True",
            "Avoid shell=True unless command construction is fixed and policy-gated.",
        ),
        ("eval(", "Avoid eval; use structured parsing or a constrained interpreter."),
        ("exec(", "Avoid exec; use explicit dispatch or a sandboxed runner."),
        ("pickle.loads(", "Avoid loading pickle from untrusted or runtime-provided data."),
    )
    out: list[HarnessCandidate] = []
    for idx, line in enumerate(read_lines(path), start=1):
        for pattern, hint in risky_patterns:
            if pattern not in line:
                continue
            out.append(
                _candidate(
                    candidate_id=stable_id("harness:security", rel_path, pattern, str(idx)),
                    matcher_id=matcher_id,
                    role="security-policy",
                    surface="policy",
                    noise_tier="precise",
                    path=rel_path,
                    line=idx,
                    title=f"Risky execution pattern: {pattern}",
                    pattern=pattern,
                    fix_hint=hint,
                    severity="error",
                )
            )
        if "yaml.load(" in line and "SafeLoader" not in line:
            out.append(
                _candidate(
                    candidate_id=stable_id("harness:security:yaml", rel_path, str(idx)),
                    matcher_id=matcher_id,
                    role="security-policy",
                    surface="policy",
                    noise_tier="precise",
                    path=rel_path,
                    line=idx,
                    title="YAML load should use SafeLoader",
                    pattern="yaml.load without SafeLoader",
                    fix_hint="Use `yaml.safe_load` or pass `Loader=yaml.SafeLoader`.",
                    severity="error",
                )
            )
    return out


def _gradient_style(path: Path, rel_path: str) -> list[HarnessCandidate]:
    text = read_text(path)
    if "radial-gradient" not in text and "gradient(" not in text:
        return []
    return [
        _candidate(
            candidate_id=stable_id("harness:frontend:gradient", rel_path),
            matcher_id="harness.frontend.gradient-heavy-style",
            role="frontend-ux",
            surface="frontend",
            noise_tier="normal",
            path=rel_path,
            line=None,
            title="Review gradient-heavy UI styling",
            pattern="gradient background",
            fix_hint=(
                "For operational surfaces, prefer restrained full-width layouts and verify screenshots "  # noqa: E501
                "at desktop and mobile widths."
            ),
            severity="info",
            gate="ALLOW",
        )
    ]


def _uncapped_agent_loop(path: Path, rel_path: str) -> list[HarnessCandidate]:
    matcher_id = "harness.runtime.uncapped-agent-loop"
    out: list[HarnessCandidate] = []
    lines = read_lines(path)
    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if "while True" not in stripped and not re.search(r"\bfor\b.+\bin range\(", stripped):
            continue
        local = window(lines, idx, radius=4).lower()
        if not any(term in local for term in ("agent", "tool", "turn", "loop", "message")):
            continue
        if any(term in local for term in ("timeout", "deadline", "budget", "max_", "limit")):
            continue
        out.append(
            _candidate(
                candidate_id=stable_id("harness:runtime:uncapped-loop", rel_path, str(idx)),
                matcher_id=matcher_id,
                role="runtime-contract",
                surface="agent-runtime",
                noise_tier="normal",
                path=rel_path,
                line=idx,
                title="Agent or tool loop appears uncapped",
                pattern="loop without visible timeout, budget, or limit",
                fix_hint="Thread a turn budget, deadline token, or explicit max-iteration guard through the loop.",  # noqa: E501
            )
        )
    return out


def _prompt_secret_leak(path: Path, rel_path: str) -> list[HarnessCandidate]:
    matcher_id = "harness.security.prompt-secret-leak"
    out: list[HarnessCandidate] = []
    secret_re = re.compile(r"\b(api[_-]?key|secret|token|password|credential)s?\b", re.I)
    for idx, line in enumerate(read_lines(path), start=1):
        lowered = line.lower()
        if "prompt" not in lowered and "system_message" not in lowered:
            continue
        if not secret_re.search(line):
            continue
        if any(term in lowered for term in ("redact", "masked", "placeholder", "do not include")):
            continue
        out.append(
            _candidate(
                candidate_id=stable_id("harness:security:prompt-secret", rel_path, str(idx)),
                matcher_id=matcher_id,
                role="security-policy",
                surface="policy",
                noise_tier="normal",
                path=rel_path,
                line=idx,
                title="Prompt path may expose secret-bearing values",
                pattern="prompt contains secret-like variable",
                fix_hint="Keep secrets out of prompts; pass opaque handles or explicitly redacted metadata instead.",  # noqa: E501
                severity="error",
                gate="BLOCK",
            )
        )
    return out


def _prompt_context_interpolation(path: Path, rel_path: str) -> list[HarnessCandidate]:
    matcher_id = "harness.security.prompt-context-interpolation"
    out: list[HarnessCandidate] = []
    prompt_terms = ("prompt", "system", "developer_message", "instruction")
    input_terms = ("user_input", "user_message", "context", "tool_result", "message.content")
    for idx, line in enumerate(read_lines(path), start=1):
        lowered = line.lower()
        if not any(term in lowered for term in prompt_terms):
            continue
        if not any(term in lowered for term in input_terms):
            continue
        if not any(token in line for token in ('f"', "f'", ".format(", "${", "+")):
            continue
        out.append(
            _candidate(
                candidate_id=stable_id("harness:security:prompt-interpolation", rel_path, str(idx)),
                matcher_id=matcher_id,
                role="security-policy",
                surface="prompting",
                noise_tier="noisy",
                path=rel_path,
                line=idx,
                title="Prompt construction mixes instructions with untrusted context",
                pattern="prompt/context interpolation",
                fix_hint="Separate instructions from user/context payloads and preserve source boundaries in the compiled prompt.",  # noqa: E501
            )
        )
    return out


def _side_effect_tool_handler(path: Path, rel_path: str) -> list[HarnessCandidate]:
    matcher_id = "harness.security.side-effect-tool-handler"
    rel_lower = rel_path.lower()
    if not any(term in rel_lower for term in ("mcp", "connector", "integration", "tool")):
        return []
    out: list[HarnessCandidate] = []
    side_effects = re.compile(r"\b(send|post|delete|update|create|write|execute|run)\b", re.I)
    for idx, line in enumerate(read_lines(path), start=1):
        local = window(read_lines(path), idx, radius=3)
        lowered = local.lower()
        if not side_effects.search(line):
            continue
        if "tool" not in lowered and "handler" not in lowered and "register" not in lowered:
            continue
        if any(term in lowered for term in ("approval", "confirm", "policy", "dry_run")):
            continue
        out.append(
            _candidate(
                candidate_id=stable_id("harness:security:side-effect-tool", rel_path, str(idx)),
                matcher_id=matcher_id,
                role="security-policy",
                surface="integrations",
                noise_tier="normal",
                path=rel_path,
                line=idx,
                title="Side-effectful tool handler may need approval policy",
                pattern="side-effectful tool handler without visible approval guard",
                fix_hint="Attach an approval, dry-run, or policy gate before exposing this handler to agents.",  # noqa: E501
            )
        )
    return out


def _file_write_boundary(path: Path, rel_path: str) -> list[HarnessCandidate]:
    matcher_id = "harness.security.file-write-boundary"
    out: list[HarnessCandidate] = []
    lines = read_lines(path)
    write_re = re.compile(
        r"(\.write_text\(|\.write_bytes\(|open\(.+['\"]w|unlink\(|rmtree\()", re.I
    )
    for idx, line in enumerate(lines, start=1):
        if not write_re.search(line):
            continue
        local = window(lines, idx, radius=4).lower()
        if any(term in local for term in ("resolve", "relative_to", "safe", "allowed", "approval")):
            continue
        out.append(
            _candidate(
                candidate_id=stable_id("harness:security:file-boundary", rel_path, str(idx)),
                matcher_id=matcher_id,
                role="security-policy",
                surface="filesystem",
                noise_tier="normal",
                path=rel_path,
                line=idx,
                title="File write/delete path lacks visible boundary check",
                pattern="file write or delete without visible path guard",
                fix_hint="Resolve the target path under an allowed root and gate destructive writes through policy.",  # noqa: E501
            )
        )
    return out


def _bridge_timeout(path: Path, rel_path: str) -> list[HarnessCandidate]:
    matcher_id = "harness.reliability.bridge-timeout"
    rel_lower = rel_path.lower()
    if not any(term in rel_lower for term in ("bridge", "session", "claude", "codex")):
        return []
    out: list[HarnessCandidate] = []
    lines = read_lines(path)
    for idx, line in enumerate(lines, start=1):
        lowered = line.lower()
        if not any(term in lowered for term in ("subprocess", "popen", "claude", "codex")):
            continue
        if "timeout" in window(lines, idx, radius=4).lower():
            continue
        out.append(
            _candidate(
                candidate_id=stable_id("harness:reliability:bridge-timeout", rel_path, str(idx)),
                matcher_id=matcher_id,
                role="reliability",
                surface="runtime",
                noise_tier="precise",
                path=rel_path,
                line=idx,
                title="Bridge or session execution has no visible timeout",
                pattern="bridge/session execution without timeout",
                fix_hint="Add a bounded timeout and persist enough failure metadata for resumed sessions.",  # noqa: E501
            )
        )
    return out
