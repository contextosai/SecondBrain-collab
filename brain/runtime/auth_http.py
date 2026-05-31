"""Shared helpers for extended agent tool sets."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

import yaml

MAX_RESPONSE_BYTES = 256_000


@dataclass
class AuthProfile:
    """Saved HTTP/auth profile for external tool integrations."""

    name: str
    base_url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    token_env: str = ""
    auth_scheme: str = "bearer"
    provider: str = ""
    query_params: dict[str, str] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "base_url": self.base_url,
            "headers": dict(self.headers),
            "token_env": self.token_env,
            "auth_scheme": self.auth_scheme,
            "provider": self.provider,
            "query_params": dict(self.query_params),
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "AuthProfile":
        return cls(
            name=str(payload.get("name", "")),
            base_url=str(payload.get("base_url", "")),
            headers={str(k): str(v) for k, v in (payload.get("headers") or {}).items()},
            token_env=str(payload.get("token_env", "")),
            auth_scheme=str(payload.get("auth_scheme", "bearer")),
            provider=str(payload.get("provider", "")),
            query_params={str(k): str(v) for k, v in (payload.get("query_params") or {}).items()},
            metadata=dict(payload.get("metadata") or {}),
        )


class AuthProfileStore:
    """JSON-backed store for saved auth profiles."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def list_profiles(self) -> list[AuthProfile]:
        payload = self._load()
        profiles = payload.get("profiles") or {}
        rows = [AuthProfile.from_dict(value) for value in profiles.values()]
        return sorted(rows, key=lambda item: item.name)

    def get_profile(self, name: str) -> AuthProfile | None:
        payload = self._load()
        profile = (payload.get("profiles") or {}).get(name)
        if not isinstance(profile, dict):
            return None
        return AuthProfile.from_dict(profile)

    def upsert_profile(self, profile: AuthProfile) -> AuthProfile:
        payload = self._load()
        profiles = payload.setdefault("profiles", {})
        profiles[profile.name] = profile.to_dict()
        self._save(payload)
        return profile

    def delete_profile(self, name: str) -> bool:
        payload = self._load()
        profiles = payload.setdefault("profiles", {})
        if name not in profiles:
            return False
        profiles.pop(name, None)
        self._save(payload)
        return True

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"profiles": {}}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"profiles": {}}

    def _save(self, payload: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=True, sort_keys=True) + "\n",
            encoding="utf-8",
        )


def merge_profile_request(
    *,
    profile: AuthProfile | None,
    path_or_url: str,
    query: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    """Resolve final URL and headers for a profiled HTTP request."""
    profile = profile or AuthProfile(name="")
    query_params = {str(k): str(v) for k, v in profile.query_params.items()}
    for key, value in (query or {}).items():
        if value is None:
            continue
        query_params[str(key)] = str(value)

    if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
        url = path_or_url
    elif profile.base_url:
        url = urlparse.urljoin(profile.base_url.rstrip("/") + "/", path_or_url.lstrip("/"))
    else:
        url = path_or_url

    parsed = urlparse.urlsplit(url)
    existing_qs = dict(urlparse.parse_qsl(parsed.query, keep_blank_values=True))
    existing_qs.update(query_params)
    url = urlparse.urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            urlparse.urlencode(existing_qs, doseq=True),
            parsed.fragment,
        )
    )

    merged_headers = {str(k): str(v) for k, v in profile.headers.items()}
    merged_headers.update({str(k): str(v) for k, v in (headers or {}).items()})
    token = os.environ.get(profile.token_env, "").strip() if profile.token_env else ""
    if token and not any(key.lower() == "authorization" for key in merged_headers):
        scheme = profile.auth_scheme.lower().strip() or "bearer"
        if scheme == "basic":
            merged_headers["Authorization"] = f"Basic {token}"
        elif scheme == "token":
            merged_headers["Authorization"] = f"Token {token}"
        else:
            merged_headers["Authorization"] = f"Bearer {token}"

    return url, merged_headers


def http_request(
    *,
    profile: AuthProfile | None,
    path_or_url: str,
    method: str = "GET",
    query: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    json_body: Any | None = None,
    body: str | bytes | None = None,
    timeout_s: int = 30,
) -> dict[str, Any]:
    """Execute an HTTP request with optional profile defaults."""
    url, merged_headers = merge_profile_request(
        profile=profile,
        path_or_url=path_or_url,
        query=query,
        headers=headers,
    )
    payload = body
    if json_body is not None:
        payload = json.dumps(json_body, ensure_ascii=True)
        merged_headers.setdefault("Content-Type", "application/json")
    data = payload.encode("utf-8") if isinstance(payload, str) else payload
    req = urlrequest.Request(url, data=data, headers=merged_headers, method=method.upper())
    try:
        from brain.kernel.network_policy import guarded_urlopen

        with guarded_urlopen(req, timeout=timeout_s) as response:
            raw = response.read(MAX_RESPONSE_BYTES)
            text = raw.decode("utf-8", errors="replace")
            content_type = response.headers.get("Content-Type", "")
            parsed_json: Any | None = None
            if "json" in content_type.lower():
                try:
                    parsed_json = json.loads(text)
                except json.JSONDecodeError:
                    parsed_json = None
            return {
                "status_code": getattr(response, "status", 200),
                "url": url,
                "headers": dict(response.headers),
                "body": text,
                "json": parsed_json,
            }
    except urlerror.HTTPError as exc:
        body_text = exc.read(MAX_RESPONSE_BYTES).decode("utf-8", errors="replace") if exc.fp else ""
        return {
            "status_code": exc.code,
            "url": url,
            "error": str(exc),
            "body": body_text,
            "headers": dict(exc.headers or {}),
        }
    except Exception as exc:
        return {"url": url, "error": str(exc)}


def load_openapi_spec(spec_path_or_url: str) -> dict[str, Any]:
    """Load an OpenAPI document from a local path or URL."""
    if spec_path_or_url.startswith("http://") or spec_path_or_url.startswith("https://"):
        from brain.kernel.network_policy import guarded_urlopen

        req = urlrequest.Request(spec_path_or_url, method="GET")
        with guarded_urlopen(req, timeout=20) as response:
            raw = response.read(MAX_RESPONSE_BYTES).decode("utf-8", errors="replace")
    else:
        raw = Path(spec_path_or_url).read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    if not isinstance(data, dict):
        raise ValueError("OpenAPI spec must decode to a JSON/YAML object")
    return data


def resolve_openapi_operation(spec: dict[str, Any], operation_id: str) -> dict[str, Any]:
    """Locate a single OpenAPI operation by operationId."""
    paths = spec.get("paths") or {}
    for path, methods in paths.items():
        if not isinstance(methods, dict):
            continue
        for method, operation in methods.items():
            if not isinstance(operation, dict):
                continue
            if str(operation.get("operationId", "")) != operation_id:
                continue
            return {
                "path": str(path),
                "method": str(method).upper(),
                "operation": operation,
                "servers": spec.get("servers") or [],
            }
    raise ValueError(f"OpenAPI operation not found: {operation_id}")


def build_openapi_request(
    *,
    spec: dict[str, Any],
    operation_id: str,
    profile: AuthProfile | None,
    path_params: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Resolve URL/method for an OpenAPI operation."""
    resolved = resolve_openapi_operation(spec, operation_id)
    path_template = resolved["path"]
    for key, value in (path_params or {}).items():
        path_template = path_template.replace(
            "{" + str(key) + "}", urlparse.quote(str(value), safe="")
        )
    servers = resolved.get("servers") or []
    default_server = ""
    if servers and isinstance(servers[0], dict):
        default_server = str(servers[0].get("url", ""))
    request_profile = profile or AuthProfile(name="", base_url=default_server)
    url, _ = merge_profile_request(
        profile=AuthProfile(
            name=request_profile.name,
            base_url=request_profile.base_url or default_server,
            headers=request_profile.headers,
            token_env=request_profile.token_env,
            auth_scheme=request_profile.auth_scheme,
            provider=request_profile.provider,
            query_params=request_profile.query_params,
            metadata=request_profile.metadata,
        ),
        path_or_url=path_template,
        query=query,
        headers=None,
    )
    return resolved["method"], url
