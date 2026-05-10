"""Gemini Grounding with Google Maps — provider implementation.

Uses the `google-genai` Python SDK (``from google import genai``).
Grounding with Google Maps is only supported on Gemini 2.x / 2.5 models
(NOT Gemini 3). The default model is ``gemini-2.5-flash``.

Environment variables (all optional when using ``GeminiMapsGrounder.from_env()``):
    GOOGLE_API_KEY / GEMINI_API_KEY         -- required for Gemini API calls
    SB_TRAVEL_MAPS_GROUNDING_MODEL          -- default gemini-2.5-flash
    SB_TRAVEL_MAPS_GROUNDING_ENABLE_WIDGET  -- default false
    SB_TRAVEL_MAPS_GROUNDING_TIMEOUT_SECONDS -- default 30
    SB_TRAVEL_MAPS_GROUNDING_MAX_RETRIES    -- default 2
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Optional

from brain.providers.setup_hints import provider_setup_hint

from .cache import GroundingCache
from .types import GroundingCitation, MapsGroundingRequest, MapsGroundingResponse

logger = logging.getLogger(__name__)

_DEFAULT_MODEL = "gemini-2.5-flash"
_DEFAULT_TIMEOUT_S = 30
_DEFAULT_MAX_RETRIES = 2


def _import_genai() -> Any:
    """Lazy-import google-genai; raise ImportError with helpful message if absent."""
    try:
        from google import genai  # type: ignore[import]

        return genai
    except ImportError as exc:
        raise ImportError(
            "google-genai is required for Maps Grounding. Install it with: pip install google-genai"
        ) from exc


def _import_types() -> Any:
    """Lazy-import google.genai.types."""
    try:
        from google.genai import types  # type: ignore[import]

        return types
    except ImportError as exc:
        raise ImportError(
            "google-genai is required for Maps Grounding. Install it with: pip install google-genai"
        ) from exc


class GeminiMapsGrounder:
    """Grounds travel queries against Google Maps via the Gemini API.

    Parameters
    ----------
    api_key:
        Gemini API key. ``from_env()`` prefers ``GOOGLE_API_KEY`` and falls back to
        ``GEMINI_API_KEY`` for compatibility.
    model:
        Gemini model ID. Must be a Gemini 2.x / 2.5 model.
    timeout_s:
        Per-request timeout in seconds.
    enable_widget_default:
        If True, always request a Maps widget context token.
    max_retries:
        Number of retries on transient errors (429 / 503).
    cache:
        Optional GroundingCache instance. Pass None to disable caching.
    """

    def __init__(
        self,
        api_key: str,
        model: str = _DEFAULT_MODEL,
        timeout_s: int = _DEFAULT_TIMEOUT_S,
        enable_widget_default: bool = False,
        max_retries: int = _DEFAULT_MAX_RETRIES,
        cache: Optional[GroundingCache] = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._timeout_s = timeout_s
        self._enable_widget_default = enable_widget_default
        self._max_retries = max_retries
        self._cache = cache

    # ── Factory ───────────────────────────────────────────────────────────────

    @classmethod
    def from_env(cls, cache: Optional[GroundingCache] = None) -> "GeminiMapsGrounder":
        """Construct from environment variables."""
        api_key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY", "")
        model = os.environ.get("SB_TRAVEL_MAPS_GROUNDING_MODEL", _DEFAULT_MODEL)
        enable_widget = os.environ.get(
            "SB_TRAVEL_MAPS_GROUNDING_ENABLE_WIDGET", "false"
        ).lower() in ("1", "true", "yes")
        timeout_s = int(
            os.environ.get("SB_TRAVEL_MAPS_GROUNDING_TIMEOUT_SECONDS", str(_DEFAULT_TIMEOUT_S))
        )
        max_retries = int(
            os.environ.get("SB_TRAVEL_MAPS_GROUNDING_MAX_RETRIES", str(_DEFAULT_MAX_RETRIES))
        )
        return cls(
            api_key=api_key,
            model=model,
            timeout_s=timeout_s,
            enable_widget_default=enable_widget,
            max_retries=max_retries,
            cache=cache,
        )

    # ── Public API ────────────────────────────────────────────────────────────

    def ground(self, request: MapsGroundingRequest) -> MapsGroundingResponse:
        """Call Gemini with Maps Grounding and return a structured response.

        Errors are caught and surfaced in ``response.error_type`` so the
        caller's travel flow is never crashed.
        """
        if not self._api_key:
            setup_hint = provider_setup_hint("gemini")
            message = "Gemini API key is not set. Configure Gemini to enable Maps Grounding."
            if setup_hint:
                message = (
                    "Gemini API key is not set. "
                    f"Configure Gemini via `{setup_hint}` to enable Maps Grounding."
                )
            return MapsGroundingResponse(
                grounded=False,
                error_type="auth_error",
                error_message=message,
                provider="gemini_api",
                model=self._model,
            )

        # Check cache first
        cache_key = request.cache_key(self._model)
        if self._cache is not None:
            cached = self._cache.get(cache_key)
            if cached is not None:
                logger.debug("grounding.cache_hit: key=%s", cache_key[:16])
                return MapsGroundingResponse.model_validate(cached)

        enable_widget = request.enable_widget or self._enable_widget_default
        t0 = time.monotonic()
        response = self._call_with_retries(request, enable_widget)
        response.latency_ms = (time.monotonic() - t0) * 1000
        response.model = self._model
        response.provider = "gemini_api"

        # Cache successful grounded responses
        if self._cache is not None and response.grounded and response.error_type is None:
            self._cache.set(cache_key, response.model_dump())

        self._emit_log(request, response)
        return response

    # ── Internal ──────────────────────────────────────────────────────────────

    def _call_with_retries(
        self, request: MapsGroundingRequest, enable_widget: bool
    ) -> MapsGroundingResponse:
        last_exc: Optional[Exception] = None
        for attempt in range(self._max_retries + 1):
            try:
                return self._call_once(request, enable_widget)
            except Exception as exc:
                last_exc = exc
                error_type = _classify_error(exc)
                if error_type not in ("rate_limit", "unavailable") or attempt >= self._max_retries:
                    break
                backoff = 2**attempt
                logger.debug(
                    "grounding: retry %d/%d after %ds (error=%s)",
                    attempt + 1,
                    self._max_retries,
                    backoff,
                    error_type,
                )
                time.sleep(backoff)

        error_type = _classify_error(last_exc)
        return MapsGroundingResponse(
            grounded=False,
            error_type=error_type,
            error_message=str(last_exc),
        )

    def _call_once(
        self, request: MapsGroundingRequest, enable_widget: bool
    ) -> MapsGroundingResponse:
        genai = _import_genai()
        types = _import_types()

        client = genai.Client(api_key=self._api_key)

        # Build prompt — include user_context if provided (no PII)
        prompt = request.query
        if request.user_context:
            prompt = f"[Context: {request.user_context}]\n\n{request.query}"

        # Build tool config
        google_maps = types.GoogleMaps(enable_widget=enable_widget)
        tool = types.Tool(google_maps=google_maps)

        config_kwargs: dict[str, Any] = {
            "tools": [tool],
        }

        # Optional lat/lng grounding
        if request.lat is not None and request.lng is not None:
            config_kwargs["tool_config"] = types.ToolConfig(
                retrieval_config=types.RetrievalConfig(
                    lat_lng=types.LatLng(
                        latitude=request.lat,
                        longitude=request.lng,
                    )
                )
            )

        gen_config = types.GenerateContentConfig(**config_kwargs)

        raw = client.models.generate_content(
            model=self._model,
            contents=prompt,
            config=gen_config,
        )

        return _parse_genai_response(raw, enable_widget)

    @staticmethod
    def _emit_log(request: MapsGroundingRequest, response: MapsGroundingResponse) -> None:
        from brain.obs.logging import log_event

        log_event(
            "travel.maps_grounding",
            grounded=response.grounded,
            citations_count=len(response.citations),
            latency_ms=round(response.latency_ms, 1),
            provider=response.provider,
            model=response.model,
            error_type=response.error_type,
            has_widget_token=response.widget_context_token is not None,
            query_len=len(request.query),
            has_latlng=request.lat is not None,
        )


# ── Parsing helpers ────────────────────────────────────────────────────────────


def _parse_genai_response(raw: Any, enable_widget: bool) -> MapsGroundingResponse:
    """Parse a google-genai GenerateContentResponse into MapsGroundingResponse."""
    text = ""
    try:
        text = raw.text or ""
    except Exception:
        pass

    citations: list[GroundingCitation] = []
    widget_token: Optional[str] = None
    raw_meta: Optional[dict] = None

    try:
        candidates = raw.candidates or []
        if candidates:
            candidate = candidates[0]
            gm = getattr(candidate, "grounding_metadata", None)
            if gm is not None:
                raw_meta = _safe_to_dict(gm)
                citations = _extract_citations(gm)
                if enable_widget:
                    widget_token = _extract_widget_token(gm)
    except Exception as exc:
        logger.debug("grounding: metadata parse error: %s", exc)

    grounded = len(citations) > 0 or (widget_token is not None)

    return MapsGroundingResponse(
        text=text,
        grounded=grounded,
        citations=citations,
        widget_context_token=widget_token,
        raw_grounding_metadata=raw_meta,
    )


def _extract_citations(grounding_metadata: Any) -> list[GroundingCitation]:
    """Pull citations from grounding_metadata.grounding_chunks."""
    citations: list[GroundingCitation] = []
    try:
        chunks = grounding_metadata.grounding_chunks or []
        for chunk in chunks:
            maps_chunk = getattr(chunk, "maps", None)
            if maps_chunk is None:
                continue
            title = str(getattr(maps_chunk, "title", "") or "")
            uri = str(getattr(maps_chunk, "uri", "") or "")
            place_id = getattr(maps_chunk, "place_id", None)
            review_id = getattr(maps_chunk, "review_id", None)
            citations.append(
                GroundingCitation(
                    title=title,
                    uri=uri,
                    place_id=str(place_id) if place_id else None,
                    review_id=str(review_id) if review_id else None,
                )
            )
    except Exception as exc:
        logger.debug("grounding: citation extraction error: %s", exc)
    return citations


def _extract_widget_token(grounding_metadata: Any) -> Optional[str]:
    """Pull google_maps_widget_context_token if present."""
    try:
        token = getattr(grounding_metadata, "google_maps_widget_context_token", None)
        return str(token) if token else None
    except Exception:
        return None


def _safe_to_dict(obj: Any) -> dict[str, Any]:
    """Best-effort convert a grounding metadata object to a plain dict for debug."""
    try:
        if hasattr(obj, "model_dump"):
            result = obj.model_dump()
            if isinstance(result, dict):
                return result
        if hasattr(obj, "__dict__"):
            return {k: str(v) for k, v in vars(obj).items() if not k.startswith("_")}
        return {"raw": str(obj)}
    except Exception:
        return {}


def _classify_error(exc: Optional[Exception]) -> str:
    """Map exception types to canonical error_type strings."""
    if exc is None:
        return "unknown"
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if "auth" in msg or "api key" in msg or "permission" in msg or "403" in msg:
        return "auth_error"
    if "429" in msg or "rate" in msg or "quota" in msg:
        return "rate_limit"
    if "timeout" in msg or "timed out" in msg:
        return "timeout"
    if "importerror" in name or "modulenot" in name:
        return "dependency_missing"
    if "503" in msg or "unavailable" in msg or "502" in msg:
        return "unavailable"
    return "api_error"
