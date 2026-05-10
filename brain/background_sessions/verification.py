"""Verification-plan runner for durable coding-agent sessions."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal, Mapping

from pydantic import BaseModel, Field


VerificationCheckStatus = Literal["pass", "fail", "error"]
VerificationRunStatus = Literal["pass", "fail"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clip(value: str, limit: int = 16_000) -> str:
    if len(value) <= limit:
        return value
    return value[: max(1, limit - 20)] + "\n...[truncated]"


class VerificationPlanError(ValueError):
    """Raised when a verification plan is malformed."""


class VerificationPlan(BaseModel):
    """Serializable verification plan accepted by ``VerificationRunner``."""

    checks: list[dict[str, Any]] = Field(default_factory=list)
    cwd: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    timeout_s: float = Field(default=30.0, gt=0)
    stop_on_failure: bool = False


class VerificationCheckResult(BaseModel):
    """Result for one verification check."""

    name: str
    check_type: str
    status: VerificationCheckStatus
    message: str = ""
    required: bool = True
    duration_ms: int = 0
    returncode: int | None = None
    stdout: str = ""
    stderr: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


class VerificationRunResult(BaseModel):
    """Aggregate result for a verification plan run."""

    status: VerificationRunStatus
    checks: list[VerificationCheckResult]
    started_at: str
    ended_at: str
    duration_ms: int

    @property
    def ok(self) -> bool:
        return self.status == "pass"


class VerificationRunner:
    """Execute deterministic local verification checks.

    Command checks require an argv list and always run with ``shell=False``.
    """

    def __init__(self, default_cwd: Path | str | None = None) -> None:
        self.default_cwd = Path(default_cwd or Path.cwd()).expanduser().resolve()

    def run_plan(self, plan: VerificationPlan | Mapping[str, Any] | list[dict[str, Any]]):
        parsed = self._coerce_plan(plan)
        started = _utc_now()
        start = time.perf_counter()
        results: list[VerificationCheckResult] = []
        base_cwd = self._resolve_path(parsed.cwd, base=self.default_cwd)

        for index, check in enumerate(parsed.checks, start=1):
            result = self._run_check(check, index=index, plan=parsed, cwd=base_cwd)
            results.append(result)
            if parsed.stop_on_failure and result.required and result.status != "pass":
                break

        failed = [row for row in results if row.required and row.status != "pass"]
        ended = _utc_now()
        return VerificationRunResult(
            status="fail" if failed else "pass",
            checks=results,
            started_at=started,
            ended_at=ended,
            duration_ms=int((time.perf_counter() - start) * 1000),
        )

    def _coerce_plan(
        self, plan: VerificationPlan | Mapping[str, Any] | list[dict[str, Any]]
    ) -> VerificationPlan:
        if isinstance(plan, VerificationPlan):
            return plan
        if isinstance(plan, list):
            return VerificationPlan(checks=plan)
        if isinstance(plan, Mapping):
            return VerificationPlan.model_validate(dict(plan))
        raise VerificationPlanError("Verification plan must be a mapping or list of checks.")

    def _run_check(
        self,
        check: dict[str, Any],
        *,
        index: int,
        plan: VerificationPlan,
        cwd: Path,
    ) -> VerificationCheckResult:
        start = time.perf_counter()
        check_type = str(check.get("type") or "").strip()
        name = str(check.get("name") or f"{check_type or 'check'}:{index}")
        required = bool(check.get("required", True))
        try:
            if check_type == "command":
                result = self._run_command(check, name=name, required=required, plan=plan, cwd=cwd)
            elif check_type == "grep":
                result = self._run_grep(check, name=name, required=required, cwd=cwd)
            elif check_type == "file_exists":
                result = self._run_file_exists(check, name=name, required=required, cwd=cwd)
            elif check_type == "json_schema":
                result = self._run_json_schema(check, name=name, required=required, cwd=cwd)
            elif check_type == "artifact_validation":
                result = self._run_artifact_validation(check, name=name, required=required, cwd=cwd)
            else:
                raise VerificationPlanError(f"Unsupported verification check type: {check_type!r}")
        except Exception as exc:  # noqa: BLE001 - errors are captured as check results
            result = VerificationCheckResult(
                name=name,
                check_type=check_type or "unknown",
                status="error",
                message=str(exc),
                required=required,
            )
        return result.model_copy(update={"duration_ms": int((time.perf_counter() - start) * 1000)})

    def _run_command(
        self,
        check: dict[str, Any],
        *,
        name: str,
        required: bool,
        plan: VerificationPlan,
        cwd: Path,
    ) -> VerificationCheckResult:
        argv = check.get("argv")
        if isinstance(check.get("cmd"), str) or isinstance(argv, str):
            raise VerificationPlanError(
                "Command checks require argv: list[str]; shell strings are not accepted."
            )
        if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv):
            raise VerificationPlanError("Command checks require a non-empty argv list.")
        if bool(check.get("shell")):
            raise VerificationPlanError("Command checks do not support shell=True.")

        check_cwd = self._resolve_path(check.get("cwd"), base=cwd)
        if not check_cwd.is_dir():
            raise VerificationPlanError(f"Command cwd does not exist: {check_cwd}")
        timeout_s = float(check.get("timeout_s", plan.timeout_s))
        env = os.environ.copy()
        env.update(_coerce_env(plan.env))
        env.update(_coerce_env(check.get("env") or {}))

        completed = subprocess.run(
            argv,
            cwd=str(check_cwd),
            env=env,
            text=True,
            capture_output=True,
            timeout=timeout_s,
            check=False,
            shell=False,
        )
        stdout = _clip(completed.stdout or "")
        stderr = _clip(completed.stderr or "")
        expected = check.get("expected_returncode", 0)
        expected_codes = (
            {int(expected)} if not isinstance(expected, list) else {int(item) for item in expected}
        )
        failures: list[str] = []
        if completed.returncode not in expected_codes:
            failures.append(f"returncode {completed.returncode} not in {sorted(expected_codes)}")
        failures.extend(_text_expectation_failures(stdout, stderr, check))
        return VerificationCheckResult(
            name=name,
            check_type="command",
            status="fail" if failures else "pass",
            message="; ".join(failures) if failures else "command passed",
            required=required,
            returncode=int(completed.returncode),
            stdout=stdout,
            stderr=stderr,
            details={
                "argv": list(argv),
                "cwd": str(check_cwd),
                "expected_returncode": sorted(expected_codes),
            },
        )

    def _run_grep(
        self,
        check: dict[str, Any],
        *,
        name: str,
        required: bool,
        cwd: Path,
    ) -> VerificationCheckResult:
        path = self._required_path(check, cwd=cwd)
        pattern = str(check.get("pattern") or "")
        if not pattern:
            raise VerificationPlanError("grep checks require a non-empty pattern.")
        if not path.is_file():
            return VerificationCheckResult(
                name=name,
                check_type="grep",
                status="fail",
                message=f"file not found: {path}",
                required=required,
                details={"path": str(path), "pattern": pattern},
            )
        text = path.read_text(encoding=str(check.get("encoding") or "utf-8"), errors="replace")
        case_sensitive = bool(check.get("case_sensitive", True))
        regex = bool(check.get("regex", True))
        if regex:
            flags = 0 if case_sensitive else re.IGNORECASE
            matched = re.search(pattern, text, flags=flags) is not None
        else:
            haystack = text if case_sensitive else text.lower()
            needle = pattern if case_sensitive else pattern.lower()
            matched = needle in haystack
        expect_match = bool(check.get("expect_match", True))
        ok = matched is expect_match
        return VerificationCheckResult(
            name=name,
            check_type="grep",
            status="pass" if ok else "fail",
            message="pattern matched" if matched else "pattern did not match",
            required=required,
            details={
                "path": str(path),
                "pattern": pattern,
                "regex": regex,
                "case_sensitive": case_sensitive,
                "expect_match": expect_match,
            },
        )

    def _run_file_exists(
        self,
        check: dict[str, Any],
        *,
        name: str,
        required: bool,
        cwd: Path,
    ) -> VerificationCheckResult:
        path = self._required_path(check, cwd=cwd)
        expect_exists = bool(check.get("expect_exists", True))
        kind = str(check.get("kind") or "any")
        exists = path.exists() or path.is_symlink()
        if exists and kind == "file":
            exists = path.is_file()
        elif exists and kind == "dir":
            exists = path.is_dir()
        ok = exists is expect_exists
        return VerificationCheckResult(
            name=name,
            check_type="file_exists",
            status="pass" if ok else "fail",
            message=f"{path} {'exists' if exists else 'does not exist'}",
            required=required,
            details={"path": str(path), "expect_exists": expect_exists, "kind": kind},
        )

    def _run_json_schema(
        self,
        check: dict[str, Any],
        *,
        name: str,
        required: bool,
        cwd: Path,
    ) -> VerificationCheckResult:
        payload = _json_payload(check, cwd=cwd)
        schema = _json_schema(check, cwd=cwd)
        errors = validate_json_schema(payload, schema)
        return VerificationCheckResult(
            name=name,
            check_type="json_schema",
            status="fail" if errors else "pass",
            message="; ".join(errors[:5]) if errors else "json schema passed",
            required=required,
            details={"error_count": len(errors)},
        )

    def _run_artifact_validation(
        self,
        check: dict[str, Any],
        *,
        name: str,
        required: bool,
        cwd: Path,
    ) -> VerificationCheckResult:
        path = self._required_path(check, cwd=cwd)
        failures: list[str] = []
        if not path.exists() or not path.is_file():
            failures.append(f"artifact not found: {path}")
            size = 0
        else:
            size = path.stat().st_size
        min_size = int(check.get("min_size_bytes", 1))
        if size < min_size:
            failures.append(f"artifact size {size} below minimum {min_size}")
        suffixes = _expected_suffixes(check)
        if suffixes and path.suffix.lower() not in suffixes:
            failures.append(f"artifact suffix {path.suffix!r} not in {sorted(suffixes)!r}")
        artifact_kind = _artifact_kind(check, path)
        details: dict[str, Any] = {
            "path": str(path),
            "size_bytes": size,
            "min_size_bytes": min_size,
            "suffix": str(check.get("suffix") or "").strip() or None,
            "suffixes": sorted(suffixes),
            "artifact_kind": artifact_kind,
        }
        if path.exists() and path.is_file():
            failures.extend(_artifact_validation_failures(path, artifact_kind, check, details))
        return VerificationCheckResult(
            name=name,
            check_type="artifact_validation",
            status="fail" if failures else "pass",
            message="; ".join(failures) if failures else "artifact validation passed",
            required=required,
            details=details,
        )

    def _required_path(self, check: dict[str, Any], *, cwd: Path) -> Path:
        raw = check.get("path")
        if raw is None:
            raise VerificationPlanError("Check requires a path.")
        return self._resolve_path(raw, base=cwd)

    def _resolve_path(self, value: Any, *, base: Path) -> Path:
        if value is None or str(value).strip() == "":
            return base
        path = Path(str(value)).expanduser()
        if not path.is_absolute():
            path = base / path
        return path.resolve(strict=False)


def _coerce_env(raw: Mapping[str, Any]) -> dict[str, str]:
    return {str(key): str(value) for key, value in raw.items()}


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)]


def _text_expectation_failures(stdout: str, stderr: str, check: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    for expected in _as_list(check.get("stdout_contains")):
        if expected not in stdout:
            failures.append(f"stdout missing {expected!r}")
    for expected in _as_list(check.get("stderr_contains")):
        if expected not in stderr:
            failures.append(f"stderr missing {expected!r}")
    for pattern in _as_list(check.get("stdout_regex")):
        if re.search(pattern, stdout) is None:
            failures.append(f"stdout does not match {pattern!r}")
    for pattern in _as_list(check.get("stderr_regex")):
        if re.search(pattern, stderr) is None:
            failures.append(f"stderr does not match {pattern!r}")
    return failures


def _json_payload(check: dict[str, Any], *, cwd: Path) -> Any:
    if "data" in check:
        return check["data"]
    raw_path = check.get("path")
    if raw_path is None:
        raise VerificationPlanError("json_schema checks require data or path.")
    path = Path(str(raw_path)).expanduser()
    if not path.is_absolute():
        path = cwd / path
    return json.loads(path.read_text(encoding="utf-8"))


def _json_schema(check: dict[str, Any], *, cwd: Path) -> dict[str, Any]:
    if isinstance(check.get("schema"), dict):
        return dict(check["schema"])
    raw_path = check.get("schema_path")
    if raw_path is None:
        raise VerificationPlanError("json_schema checks require schema or schema_path.")
    path = Path(str(raw_path)).expanduser()
    if not path.is_absolute():
        path = cwd / path
    schema = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(schema, dict):
        raise VerificationPlanError("JSON schema must be an object.")
    return schema


def _expected_suffixes(check: dict[str, Any]) -> set[str]:
    suffixes = {str(item).lower() for item in _as_list(check.get("suffixes")) if str(item)}
    suffix = str(check.get("suffix") or "").strip().lower()
    if suffix:
        suffixes.add(suffix)
    return {suffix if suffix.startswith(".") else f".{suffix}" for suffix in suffixes}


def _artifact_kind(check: dict[str, Any], path: Path) -> str:
    explicit = str(
        check.get("artifact_kind") or check.get("format") or check.get("validator") or ""
    ).strip()
    if explicit:
        return explicit.lower()
    suffix = path.suffix.lower()
    if suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        return "screenshot"
    if suffix in {".html", ".htm"}:
        return "rendered_ui"
    if suffix == ".json":
        return "json_data"
    if suffix in {".md", ".markdown", ".txt"}:
        return "document"
    if suffix in {".pdf", ".docx"}:
        return "document"
    if suffix in {".pptx", ".key"}:
        return "deck"
    return "generic"


def _artifact_validation_failures(
    path: Path,
    artifact_kind: str,
    check: dict[str, Any],
    details: dict[str, Any],
) -> list[str]:
    if artifact_kind in {"generic", "file", "artifact"}:
        return []
    if artifact_kind in {"screenshot", "image", "rendered_image"}:
        return _image_artifact_failures(path, check, details)
    if artifact_kind in {"rendered_ui", "html", "ui"}:
        return _html_artifact_failures(path, check, details)
    if artifact_kind in {"json", "json_data"}:
        return _json_artifact_failures(path, check, details)
    if artifact_kind in {"document", "doc", "docs", "rendered_doc"}:
        return _document_artifact_failures(path, details)
    if artifact_kind in {"deck", "slides", "presentation"}:
        return _deck_artifact_failures(path, details)
    return [f"unsupported artifact kind: {artifact_kind!r}"]


def _image_artifact_failures(
    path: Path,
    check: dict[str, Any],
    details: dict[str, Any],
) -> list[str]:
    failures: list[str] = []
    detected = _detect_image_type(path)
    if not detected:
        return ["artifact is not a recognized image"]
    details["detected_image_type"] = detected
    expected_types = _expected_image_types(check)
    if expected_types:
        details["expected_image_types"] = sorted(expected_types)
        if detected not in expected_types:
            failures.append(f"image type {detected!r} not in {sorted(expected_types)!r}")
    dimensions = _image_dimensions(path, detected)
    if dimensions is not None:
        width, height = dimensions
        details["width"] = width
        details["height"] = height
        min_width = int(check.get("min_width", 1))
        min_height = int(check.get("min_height", 1))
        if width < min_width:
            failures.append(f"image width {width} below minimum {min_width}")
        if height < min_height:
            failures.append(f"image height {height} below minimum {min_height}")
        min_pixels = check.get("min_pixels")
        max_pixels = check.get("max_pixels")
        pixels = width * height
        details["pixel_count"] = pixels
        if min_pixels is not None and pixels < int(min_pixels):
            failures.append(f"image pixel count {pixels} below minimum {int(min_pixels)}")
        if max_pixels is not None and pixels > int(max_pixels):
            failures.append(f"image pixel count {pixels} above maximum {int(max_pixels)}")
        aspect_ratio = width / height if height else 0
        details["aspect_ratio"] = aspect_ratio
        min_aspect = check.get("min_aspect_ratio")
        max_aspect = check.get("max_aspect_ratio")
        if min_aspect is not None and aspect_ratio < float(min_aspect):
            failures.append(
                f"image aspect ratio {aspect_ratio:.3f} below minimum {float(min_aspect):.3f}"
            )
        if max_aspect is not None and aspect_ratio > float(max_aspect):
            failures.append(
                f"image aspect ratio {aspect_ratio:.3f} above maximum {float(max_aspect):.3f}"
            )
    elif check.get("min_width") is not None or check.get("min_height") is not None:
        failures.append(f"image dimensions are not available for {detected}")
    return failures


def _image_dimensions(path: Path, detected: str) -> tuple[int, int] | None:
    data = path.read_bytes()
    if detected == "png" and len(data) >= 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if detected == "gif" and len(data) >= 10:
        return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
    if detected == "jpeg":
        return _jpeg_dimensions(data)
    if detected == "webp":
        return _webp_dimensions(data)
    return None


def _detect_image_type(path: Path) -> str | None:
    data = path.read_bytes()[:32]
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _expected_image_types(check: dict[str, Any]) -> set[str]:
    raw = [
        *_as_list(check.get("expected_image_types")),
        *_as_list(check.get("allowed_image_types")),
        *_as_list(check.get("expected_image_type")),
    ]
    normalized: set[str] = set()
    for item in raw:
        value = item.lower().strip().lstrip(".")
        if value in {"jpg", "jpe"}:
            value = "jpeg"
        if value:
            normalized.add(value)
    return normalized


def _jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    if not data.startswith(b"\xff\xd8"):
        return None
    offset = 2
    sof_markers = {
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
    }
    standalone_markers = {0x01, *range(0xD0, 0xD9)}
    while offset + 4 <= len(data):
        if data[offset] != 0xFF:
            offset += 1
            continue
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        if offset >= len(data):
            return None
        marker = data[offset]
        offset += 1
        if marker in standalone_markers:
            continue
        if offset + 2 > len(data):
            return None
        segment_length = int.from_bytes(data[offset : offset + 2], "big")
        if segment_length < 2 or offset + segment_length > len(data):
            return None
        if marker in sof_markers and segment_length >= 7:
            height = int.from_bytes(data[offset + 3 : offset + 5], "big")
            width = int.from_bytes(data[offset + 5 : offset + 7], "big")
            return width, height
        offset += segment_length
    return None


def _webp_dimensions(data: bytes) -> tuple[int, int] | None:
    if len(data) < 30 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        return width, height
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        width = int.from_bytes(data[26:28], "little") & 0x3FFF
        height = int.from_bytes(data[28:30], "little") & 0x3FFF
        return width, height
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
        return width, height
    return None


def _html_artifact_failures(
    path: Path, check: dict[str, Any], details: dict[str, Any]
) -> list[str]:
    text = path.read_text(encoding=str(check.get("encoding") or "utf-8"), errors="replace")
    lowered = text.lower()
    summary = _HtmlArtifactSummary.from_text(text)
    details["text_length"] = len(text)
    details["visible_text_chars"] = len(summary.visible_text)
    details["title"] = summary.title
    details["tag_counts"] = dict(sorted(summary.tag_counts.items()))
    failures: list[str] = []
    if "<html" not in lowered and "<!doctype html" not in lowered:
        failures.append("HTML artifact is missing an html or doctype marker")
    if bool(check.get("require_body", True)) and "<body" not in lowered:
        failures.append("HTML artifact is missing a body marker")
    min_visible = check.get("min_visible_text_chars")
    if min_visible is not None and len(summary.visible_text) < int(min_visible):
        failures.append(
            f"HTML visible text length {len(summary.visible_text)} below minimum {int(min_visible)}"
        )
    for expected in _as_list(check.get("required_text")):
        if expected and expected not in summary.visible_text:
            failures.append(f"HTML visible text missing {expected!r}")
    for forbidden in _as_list(check.get("forbidden_text")):
        if forbidden and forbidden in summary.visible_text:
            failures.append(f"HTML visible text contains forbidden text {forbidden!r}")
    for selector in _as_list(check.get("required_selectors")):
        if selector and not summary.has_selector(selector):
            failures.append(f"HTML missing required selector {selector!r}")
    for pattern in _as_list(check.get("forbidden_patterns")):
        if pattern and re.search(pattern, text):
            failures.append(f"HTML matches forbidden pattern {pattern!r}")
    if bool(check.get("require_no_placeholder_markers", False)):
        placeholder_hits = _placeholder_hits(summary.visible_text)
        if placeholder_hits:
            details["placeholder_hits"] = placeholder_hits
            failures.append(f"HTML visible text has placeholder markers: {placeholder_hits!r}")
    if bool(check.get("validate_local_assets", False)):
        missing_assets = _missing_local_html_assets(path, check, summary.local_assets)
        details["local_asset_count"] = len(summary.local_assets)
        details["missing_local_assets"] = missing_assets
        if missing_assets:
            failures.append(f"HTML missing local assets: {missing_assets!r}")
    return failures


class _HtmlArtifactSummary(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tag_counts: dict[str, int] = {}
        self._records: list[tuple[str, dict[str, str]]] = []
        self._visible_text_parts: list[str] = []
        self._title_parts: list[str] = []
        self._hidden_stack: list[str] = []
        self._in_title = False
        self.local_assets: list[str] = []

    @classmethod
    def from_text(cls, text: str) -> "_HtmlArtifactSummary":
        parser = cls()
        parser.feed(text)
        parser.close()
        return parser

    @property
    def visible_text(self) -> str:
        return " ".join(" ".join(self._visible_text_parts).split())

    @property
    def title(self) -> str:
        return " ".join(" ".join(self._title_parts).split())

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._record_tag(tag, attrs, enter_special=True)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._record_tag(tag, attrs, enter_special=False)

    def _record_tag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
        *,
        enter_special: bool,
    ) -> None:
        tag = tag.lower()
        attr_map = {str(key).lower(): str(value or "") for key, value in attrs}
        self.tag_counts[tag] = self.tag_counts.get(tag, 0) + 1
        self._records.append((tag, attr_map))
        if enter_special and tag in {"script", "style", "template", "noscript"}:
            self._hidden_stack.append(tag)
        if enter_special and tag == "title":
            self._in_title = True
        self.local_assets.extend(_html_local_assets(tag, attr_map))

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._hidden_stack and self._hidden_stack[-1] == tag:
            self._hidden_stack.pop()
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if not text:
            return
        if self._in_title:
            self._title_parts.append(text)
        elif not self._hidden_stack:
            self._visible_text_parts.append(text)

    def has_selector(self, selector: str) -> bool:
        parsed = _parse_simple_selector(selector)
        if parsed is None:
            return False
        expected_tag, expected_id, expected_class = parsed
        for tag, attrs in self._records:
            if expected_tag and tag != expected_tag:
                continue
            if expected_id and attrs.get("id") != expected_id:
                continue
            if expected_class:
                classes = set(attrs.get("class", "").split())
                if expected_class not in classes:
                    continue
            return True
        return False


def _parse_simple_selector(selector: str) -> tuple[str | None, str | None, str | None] | None:
    text = selector.strip()
    if not text or any(char.isspace() for char in text):
        return None
    tag: str | None = None
    element_id: str | None = None
    class_name: str | None = None
    if "#" in text:
        text, element_id = text.split("#", 1)
        if "." in element_id:
            element_id, class_name = element_id.split(".", 1)
    if "." in text:
        text, class_name = text.split(".", 1)
    if text:
        tag = text.lower()
    return tag, element_id or None, class_name or None


def _html_local_assets(tag: str, attrs: dict[str, str]) -> list[str]:
    values: list[str] = []
    if tag in {"img", "script", "iframe", "source", "video", "audio"}:
        values.extend(_as_list(attrs.get("src")))
    if tag == "link":
        values.extend(_as_list(attrs.get("href")))
    if "srcset" in attrs:
        for candidate in attrs["srcset"].split(","):
            values.append(candidate.strip().split(" ")[0])
    return [value for value in values if _is_relative_asset_ref(value)]


def _is_relative_asset_ref(value: str) -> bool:
    text = value.strip()
    if not text or text.startswith(("#", "/", "//")):
        return False
    return not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", text)


def _missing_local_html_assets(
    html_path: Path, check: dict[str, Any], asset_refs: list[str]
) -> list[str]:
    raw_root = check.get("asset_root")
    asset_root = Path(str(raw_root)).expanduser() if raw_root else html_path.parent
    if not asset_root.is_absolute():
        asset_root = html_path.parent / asset_root
    missing: list[str] = []
    for asset_ref in dict.fromkeys(asset_refs):
        if not (asset_root / asset_ref).resolve(strict=False).is_file():
            missing.append(asset_ref)
    return missing


def _placeholder_hits(text: str) -> list[str]:
    patterns = [r"\{\{[^}]+\}\}", r"\[\[[^\]]+\]\]", r"\bTODO\b", r"\bFIXME\b"]
    hits: list[str] = []
    for pattern in patterns:
        if re.search(pattern, text):
            hits.append(pattern)
    return hits


def _json_artifact_failures(
    path: Path, check: dict[str, Any], details: dict[str, Any]
) -> list[str]:
    try:
        payload = json.loads(path.read_text(encoding=str(check.get("encoding") or "utf-8")))
    except json.JSONDecodeError as exc:
        return [f"JSON artifact is invalid: {exc.msg}"]
    details["json_type"] = type(payload).__name__
    schema = check.get("schema")
    if isinstance(schema, dict):
        errors = validate_json_schema(payload, schema)
        details["schema_error_count"] = len(errors)
        return errors[:5]
    return []


def _document_artifact_failures(path: Path, details: dict[str, Any]) -> list[str]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return [] if path.read_bytes().startswith(b"%PDF-") else ["PDF artifact has invalid header"]
    if suffix == ".docx":
        required = {"[Content_Types].xml", "word/document.xml"}
        return _zip_member_failures(path, required, details)
    if suffix in {".md", ".markdown", ".txt"}:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        details["text_length"] = len(text)
        return [] if text else ["text document artifact is empty"]
    return []


def _deck_artifact_failures(path: Path, details: dict[str, Any]) -> list[str]:
    if path.suffix.lower() != ".pptx":
        return []
    return _zip_member_failures(path, {"[Content_Types].xml", "ppt/presentation.xml"}, details)


def _zip_member_failures(
    path: Path, required_members: set[str], details: dict[str, Any]
) -> list[str]:
    try:
        with zipfile.ZipFile(path) as archive:
            members = set(archive.namelist())
    except zipfile.BadZipFile:
        return ["artifact is not a valid zip package"]
    missing = sorted(required_members - members)
    details["zip_member_count"] = len(members)
    details["required_members"] = sorted(required_members)
    if missing:
        return [f"artifact zip package missing required members: {missing!r}"]
    return []


def validate_json_schema(payload: Any, schema: dict[str, Any]) -> list[str]:
    """Validate JSON data against a schema.

    Uses ``jsonschema`` when available and falls back to a small Draft-7 subset
    that covers the runtime verification checks used in offline tests.
    """

    try:
        import jsonschema  # type: ignore[import-untyped]
    except ImportError:
        return _fallback_schema_errors(payload, schema)

    validator = jsonschema.Draft7Validator(schema)
    return [
        f"{'.'.join(map(str, error.path)) or '$'}: {error.message}"
        for error in validator.iter_errors(payload)
    ]


def _fallback_schema_errors(payload: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    errors: list[str] = []
    expected_type = schema.get("type")
    if expected_type is not None and not _matches_json_type(payload, expected_type):
        errors.append(f"{path}: expected type {expected_type!r}")
        return errors
    if "const" in schema and payload != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}")
    if "enum" in schema and payload not in schema["enum"]:
        errors.append(f"{path}: expected one of {schema['enum']!r}")
    if isinstance(payload, dict):
        required = schema.get("required") or []
        for key in required:
            if key not in payload:
                errors.append(f"{path}: missing required property {key!r}")
        properties = schema.get("properties") or {}
        if isinstance(properties, dict):
            for key, child_schema in properties.items():
                if key in payload and isinstance(child_schema, dict):
                    errors.extend(
                        _fallback_schema_errors(payload[key], child_schema, f"{path}.{key}")
                    )
        if schema.get("additionalProperties") is False and isinstance(properties, dict):
            extra = sorted(set(payload) - set(properties))
            for key in extra:
                errors.append(f"{path}: unexpected property {key!r}")
    if isinstance(payload, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(payload):
            errors.extend(_fallback_schema_errors(item, schema["items"], f"{path}[{index}]"))
    return errors


def _matches_json_type(value: Any, expected: Any) -> bool:
    if isinstance(expected, list):
        return any(_matches_json_type(value, item) for item in expected)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    return True
