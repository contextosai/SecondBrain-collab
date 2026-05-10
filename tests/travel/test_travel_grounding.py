"""Tests for brain.travel.grounding — Gemini Maps Grounding.

Coverage:
- MapsGroundingRequest / MapsGroundingResponse / GroundingCitation (types)
- needs_maps_grounding gating policy
- GeminiMapsGrounder.ground() with mocked google-genai client
- _parse_genai_response: citations, widget token, error paths
- GroundingCache: hit / miss / TTL expiry
- TravelConciergeService integration: grounding appended but no crash on failure
"""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


# ── Types ──────────────────────────────────────────────────────────────────────


class TestMapsGroundingRequest:
    def test_cache_key_stable(self):
        from brain.travel.grounding.types import MapsGroundingRequest

        r1 = MapsGroundingRequest(query="Restaurants in Mumbai", lat=19.07, lng=72.87)
        r2 = MapsGroundingRequest(query="Restaurants in Mumbai", lat=19.07, lng=72.87)
        assert r1.cache_key("gemini-2.5-flash") == r2.cache_key("gemini-2.5-flash")

    def test_cache_key_differs_by_query(self):
        from brain.travel.grounding.types import MapsGroundingRequest

        r1 = MapsGroundingRequest(query="Cafes in Goa")
        r2 = MapsGroundingRequest(query="Hotels in Goa")
        assert r1.cache_key("gemini-2.5-flash") != r2.cache_key("gemini-2.5-flash")

    def test_cache_key_differs_by_model(self):
        from brain.travel.grounding.types import MapsGroundingRequest

        r = MapsGroundingRequest(query="things to do in Jaipur")
        assert r.cache_key("gemini-2.5-flash") != r.cache_key("gemini-2.0-flash")

    def test_cache_key_rounds_latlng(self):
        from brain.travel.grounding.types import MapsGroundingRequest

        # Both round to lat=19.07, lng=72.87 after round(..., 2)
        r1 = MapsGroundingRequest(query="Parks nearby", lat=19.071, lng=72.874)
        r2 = MapsGroundingRequest(query="Parks nearby", lat=19.074, lng=72.872)
        assert r1.cache_key("gemini-2.5-flash") == r2.cache_key("gemini-2.5-flash")

    def test_no_latlng(self):
        from brain.travel.grounding.types import MapsGroundingRequest

        r = MapsGroundingRequest(query="best rooftop bars")
        key = r.cache_key("gemini-2.5-flash")
        assert isinstance(key, str) and len(key) == 64  # sha256 hex

    def test_to_dict_citation(self):
        from brain.travel.grounding.types import GroundingCitation

        c = GroundingCitation(
            title="Taj Hotel", uri="https://maps.google.com/?q=taj", place_id="abc123"
        )
        d = c.to_dict()
        assert d["title"] == "Taj Hotel"
        assert d["place_id"] == "abc123"
        assert "review_id" not in d

    def test_response_to_dict(self):
        from brain.travel.grounding.types import MapsGroundingResponse, GroundingCitation

        resp = MapsGroundingResponse(
            text="Here are some places",
            grounded=True,
            citations=[GroundingCitation(title="Place A", uri="http://example.com")],
            provider="gemini_api",
            model="gemini-2.5-flash",
            latency_ms=123.4,
        )
        d = resp.to_dict()
        assert d["grounded"] is True
        assert len(d["citations"]) == 1
        assert d["citations"][0]["title"] == "Place A"


# ── Policy ─────────────────────────────────────────────────────────────────────


class TestNeedsMapsGrounding:
    def _gate(self, query: str, **kwargs) -> bool:
        from brain.travel.grounding.policy import needs_maps_grounding

        return needs_maps_grounding(query, **kwargs)

    # Positive cases — geo intent
    @pytest.mark.parametrize(
        "query",
        [
            "Best vegetarian restaurants near Connaught Place",
            "Things to do in Goa",
            "Cafes nearby",
            "Opening hours for Lal Qila",
            "Hotels near me",
            "How to get to Hampi from Bangalore",
            "Tourist spots in Mysore",
            "Where to eat in Dharamshala",
            "Distance from Chennai airport",
            "Walking distance to beach",
            "Map of Pondicherry",
            "Route to Kovalam",
        ],
    )
    def test_geo_queries_trigger_grounding(self, query: str):
        assert self._gate(query) is True

    # Negative cases — no geo intent
    @pytest.mark.parametrize(
        "query",
        [
            "Plan a trip from Delhi to Shimla for 5 days",
            "What is the best time to visit Rajasthan?",
            "Book a flight from BLR to DEL",
            "What documents do I need for a UK visa?",
            "Budget for a 10-day Europe trip",
        ],
    )
    def test_non_geo_queries_skip_grounding(self, query: str):
        assert self._gate(query) is False

    def test_override_true(self):
        assert self._gate("Completely unrelated query", override=True) is True

    def test_override_false(self):
        assert self._gate("Restaurants near me", override=False) is False


# ── Cache ──────────────────────────────────────────────────────────────────────


class TestGroundingCache:
    @pytest.fixture
    def cache(self, tmp_path: Path):
        from brain.travel.grounding.cache import GroundingCache

        return GroundingCache(db_path=tmp_path / "test_cache.db", default_ttl_seconds=3600)

    def test_miss_returns_none(self, cache):
        assert cache.get("nonexistent_key") is None

    def test_set_and_get(self, cache):
        data = {"text": "Some result", "grounded": True}
        cache.set("key1", data)
        result = cache.get("key1")
        assert result == data

    def test_ttl_expiry(self, cache):
        data = {"text": "result"}
        cache.set("key2", data, ttl_seconds=1)
        assert cache.get("key2") == data  # fresh
        # Manually expire by patching time
        with patch("brain.travel.grounding.cache.time") as mock_time:
            mock_time.time.return_value = time.time() + 10  # 10s later
            assert cache.get("key2") is None

    def test_overwrite(self, cache):
        cache.set("key3", {"v": 1})
        cache.set("key3", {"v": 2})
        assert cache.get("key3") == {"v": 2}

    def test_delete(self, cache):
        cache.set("key4", {"v": 1})
        cache.delete("key4")
        assert cache.get("key4") is None

    def test_purge_expired(self, cache):
        cache.set("k_alive", {"v": "alive"}, ttl_seconds=3600)
        cache.set("k_dead", {"v": "dead"}, ttl_seconds=1)
        with patch("brain.travel.grounding.cache.time") as mock_time:
            mock_time.time.return_value = time.time() + 10
            removed = cache.purge_expired()
        assert removed == 1
        assert cache.get("k_alive") is not None


# ── GeminiMapsGrounder ─────────────────────────────────────────────────────────


def _make_fake_genai_response(
    text: str = "Great restaurants here.",
    chunks: list[dict] | None = None,
    widget_token: str | None = None,
) -> MagicMock:
    """Build a fake google-genai GenerateContentResponse."""
    resp = MagicMock()
    resp.text = text

    # Build grounding_metadata
    gm = MagicMock()

    # Build chunks
    fake_chunks = []
    for ch in chunks or []:
        chunk = MagicMock()
        maps_attr = MagicMock()
        maps_attr.title = ch.get("title", "")
        maps_attr.uri = ch.get("uri", "")
        maps_attr.place_id = ch.get("place_id")
        maps_attr.review_id = ch.get("review_id")
        chunk.maps = maps_attr
        fake_chunks.append(chunk)
    gm.grounding_chunks = fake_chunks
    gm.google_maps_widget_context_token = widget_token

    candidate = MagicMock()
    candidate.grounding_metadata = gm

    resp.candidates = [candidate]
    return resp


def _build_genai_module(fake_response: MagicMock) -> tuple[MagicMock, MagicMock]:
    """Return (fake_genai_module, fake_types_module) that produce fake_response."""
    # types module
    fake_types = MagicMock()
    fake_types.Tool = MagicMock(return_value=MagicMock())
    fake_types.GoogleMaps = MagicMock(return_value=MagicMock())
    fake_types.GenerateContentConfig = MagicMock(return_value=MagicMock())
    fake_types.ToolConfig = MagicMock(return_value=MagicMock())
    fake_types.RetrievalConfig = MagicMock(return_value=MagicMock())
    fake_types.LatLng = MagicMock(return_value=MagicMock())

    # genai module
    fake_client_instance = MagicMock()
    fake_client_instance.models.generate_content.return_value = fake_response
    fake_genai = MagicMock()
    fake_genai.Client.return_value = fake_client_instance

    return fake_genai, fake_types


class TestGeminiMapsGrounder:
    @pytest.fixture
    def grounder_no_cache(self):
        from brain.travel.grounding.gemini_maps import GeminiMapsGrounder

        return GeminiMapsGrounder(api_key="test-key", model="gemini-2.5-flash", cache=None)

    def test_missing_api_key_returns_error_response(self):
        from brain.travel.grounding.gemini_maps import GeminiMapsGrounder
        from brain.travel.grounding.types import MapsGroundingRequest

        grounder = GeminiMapsGrounder(api_key="", model="gemini-2.5-flash", cache=None)
        resp = grounder.ground(MapsGroundingRequest(query="cafes near me"))

        assert resp.grounded is False
        assert resp.error_type == "auth_error"
        assert "scripts/sb-secrets set GOOGLE_API_KEY ..." in resp.error_message

    def test_successful_grounding_with_citations(self, grounder_no_cache):
        from brain.travel.grounding.types import MapsGroundingRequest

        fake_resp = _make_fake_genai_response(
            text="Here are the best cafes near you.",
            chunks=[
                {
                    "title": "Blue Tokai Coffee",
                    "uri": "https://maps.google.com/?q=blue+tokai",
                    "place_id": "ChIJ_abc",
                },
                {"title": "Third Wave Coffee", "uri": "https://maps.google.com/?q=third+wave"},
            ],
        )
        fake_genai, fake_types = _build_genai_module(fake_resp)

        with (
            patch("brain.travel.grounding.gemini_maps._import_genai", return_value=fake_genai),
            patch("brain.travel.grounding.gemini_maps._import_types", return_value=fake_types),
        ):
            resp = grounder_no_cache.ground(MapsGroundingRequest(query="best cafes in Bangalore"))

        assert resp.grounded is True
        assert resp.text == "Here are the best cafes near you."
        assert len(resp.citations) == 2
        assert resp.citations[0].title == "Blue Tokai Coffee"
        assert resp.citations[0].place_id == "ChIJ_abc"
        assert resp.citations[1].title == "Third Wave Coffee"
        assert resp.citations[1].place_id is None

    def test_widget_token_returned_when_requested(self, grounder_no_cache):
        from brain.travel.grounding.types import MapsGroundingRequest

        fake_resp = _make_fake_genai_response(
            text="Map results",
            chunks=[{"title": "Place", "uri": "http://example.com"}],
            widget_token="widget_tok_abc123",
        )
        fake_genai, fake_types = _build_genai_module(fake_resp)

        with (
            patch("brain.travel.grounding.gemini_maps._import_genai", return_value=fake_genai),
            patch("brain.travel.grounding.gemini_maps._import_types", return_value=fake_types),
        ):
            resp = grounder_no_cache.ground(
                MapsGroundingRequest(query="restaurants near me", enable_widget=True)
            )

        assert resp.widget_context_token == "widget_tok_abc123"

    def test_latlng_passed_to_api(self, grounder_no_cache):
        from brain.travel.grounding.types import MapsGroundingRequest

        fake_resp = _make_fake_genai_response(text="result", chunks=[])
        fake_genai, fake_types = _build_genai_module(fake_resp)

        with (
            patch("brain.travel.grounding.gemini_maps._import_genai", return_value=fake_genai),
            patch("brain.travel.grounding.gemini_maps._import_types", return_value=fake_types),
        ):
            grounder_no_cache.ground(
                MapsGroundingRequest(query="places nearby", lat=12.97, lng=77.59)
            )

        # ToolConfig should have been constructed (lat/lng path)
        assert fake_types.ToolConfig.called
        assert fake_types.RetrievalConfig.called
        assert fake_types.LatLng.called

    def test_no_latlng_skips_tool_config(self, grounder_no_cache):
        from brain.travel.grounding.types import MapsGroundingRequest

        fake_resp = _make_fake_genai_response(text="result", chunks=[])
        fake_genai, fake_types = _build_genai_module(fake_resp)

        with (
            patch("brain.travel.grounding.gemini_maps._import_genai", return_value=fake_genai),
            patch("brain.travel.grounding.gemini_maps._import_types", return_value=fake_types),
        ):
            grounder_no_cache.ground(MapsGroundingRequest(query="best beach"))

        assert not fake_types.ToolConfig.called

    def test_api_error_returns_error_response(self, grounder_no_cache):
        from brain.travel.grounding.types import MapsGroundingRequest

        fake_genai = MagicMock()
        fake_types = MagicMock()
        fake_genai.Client.return_value.models.generate_content.side_effect = RuntimeError(
            "503 Service Unavailable"
        )

        with (
            patch("brain.travel.grounding.gemini_maps._import_genai", return_value=fake_genai),
            patch("brain.travel.grounding.gemini_maps._import_types", return_value=fake_types),
        ):
            resp = grounder_no_cache.ground(MapsGroundingRequest(query="places"))

        assert resp.grounded is False
        assert resp.error_type in ("unavailable", "api_error")
        assert resp.error_message is not None

    def test_import_error_returns_dependency_missing(self, grounder_no_cache):
        from brain.travel.grounding.types import MapsGroundingRequest

        with patch(
            "brain.travel.grounding.gemini_maps._import_genai",
            side_effect=ImportError("google-genai not installed"),
        ):
            resp = grounder_no_cache.ground(MapsGroundingRequest(query="cafes near me"))

        assert resp.error_type == "dependency_missing"

    def test_cache_hit_skips_api(self, tmp_path):
        from brain.travel.grounding.gemini_maps import GeminiMapsGrounder
        from brain.travel.grounding.cache import GroundingCache
        from brain.travel.grounding.types import MapsGroundingRequest, MapsGroundingResponse

        cache = GroundingCache(db_path=tmp_path / "cache.db")
        grounder = GeminiMapsGrounder(api_key="key", model="gemini-2.5-flash", cache=cache)

        req = MapsGroundingRequest(query="museums in Kolkata")
        key = req.cache_key("gemini-2.5-flash")

        # Pre-populate cache
        cached_data = MapsGroundingResponse(
            text="Cached result",
            grounded=True,
            provider="gemini_api",
            model="gemini-2.5-flash",
        ).model_dump()
        cache.set(key, cached_data)

        fake_genai = MagicMock()
        with patch("brain.travel.grounding.gemini_maps._import_genai", return_value=fake_genai):
            resp = grounder.ground(req)

        # API should NOT have been called
        assert not fake_genai.Client.called
        assert resp.text == "Cached result"
        assert resp.grounded is True

    def test_successful_response_is_cached(self, tmp_path):
        from brain.travel.grounding.gemini_maps import GeminiMapsGrounder
        from brain.travel.grounding.cache import GroundingCache
        from brain.travel.grounding.types import MapsGroundingRequest

        cache = GroundingCache(db_path=tmp_path / "cache2.db")
        grounder = GeminiMapsGrounder(api_key="key", model="gemini-2.5-flash", cache=cache)

        req = MapsGroundingRequest(query="things to do in Jaipur")
        key = req.cache_key("gemini-2.5-flash")

        fake_resp = _make_fake_genai_response(
            text="Visit Amber Fort!",
            chunks=[{"title": "Amber Fort", "uri": "http://maps.example.com/amber"}],
        )
        fake_genai, fake_types = _build_genai_module(fake_resp)

        with (
            patch("brain.travel.grounding.gemini_maps._import_genai", return_value=fake_genai),
            patch("brain.travel.grounding.gemini_maps._import_types", return_value=fake_types),
        ):
            grounder.ground(req)

        # Should now be in cache
        cached = cache.get(key)
        assert cached is not None
        assert cached["text"] == "Visit Amber Fort!"

    def test_error_response_not_cached(self, tmp_path):
        from brain.travel.grounding.gemini_maps import GeminiMapsGrounder
        from brain.travel.grounding.cache import GroundingCache
        from brain.travel.grounding.types import MapsGroundingRequest

        cache = GroundingCache(db_path=tmp_path / "cache3.db")
        grounder = GeminiMapsGrounder(api_key="key", model="gemini-2.5-flash", cache=cache)

        req = MapsGroundingRequest(query="cafes nearby")
        key = req.cache_key("gemini-2.5-flash")

        fake_genai = MagicMock()
        fake_types = MagicMock()
        fake_genai.Client.return_value.models.generate_content.side_effect = RuntimeError("fail")

        with (
            patch("brain.travel.grounding.gemini_maps._import_genai", return_value=fake_genai),
            patch("brain.travel.grounding.gemini_maps._import_types", return_value=fake_types),
        ):
            grounder.ground(req)

        assert cache.get(key) is None

    def test_from_env_reads_env_vars(self, monkeypatch):
        from brain.travel.grounding.gemini_maps import GeminiMapsGrounder

        monkeypatch.setenv("GOOGLE_API_KEY", "env-test-key")
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.setenv("SB_TRAVEL_MAPS_GROUNDING_MODEL", "gemini-2.0-flash")
        monkeypatch.setenv("SB_TRAVEL_MAPS_GROUNDING_TIMEOUT_SECONDS", "45")
        monkeypatch.setenv("SB_TRAVEL_MAPS_GROUNDING_MAX_RETRIES", "3")
        monkeypatch.setenv("SB_TRAVEL_MAPS_GROUNDING_ENABLE_WIDGET", "true")

        g = GeminiMapsGrounder.from_env()
        assert g._api_key == "env-test-key"
        assert g._model == "gemini-2.0-flash"
        assert g._timeout_s == 45
        assert g._max_retries == 3
        assert g._enable_widget_default is True

    def test_from_env_falls_back_to_gemini_api_key(self, monkeypatch):
        from brain.travel.grounding.gemini_maps import GeminiMapsGrounder

        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        monkeypatch.setenv("GEMINI_API_KEY", "legacy-env-key")

        g = GeminiMapsGrounder.from_env()
        assert g._api_key == "legacy-env-key"

    def test_user_context_prepended_to_prompt(self, grounder_no_cache):
        from brain.travel.grounding.types import MapsGroundingRequest

        fake_resp = _make_fake_genai_response(text="result", chunks=[])
        fake_genai, fake_types = _build_genai_module(fake_resp)

        with (
            patch("brain.travel.grounding.gemini_maps._import_genai", return_value=fake_genai),
            patch("brain.travel.grounding.gemini_maps._import_types", return_value=fake_types),
        ):
            grounder_no_cache.ground(
                MapsGroundingRequest(
                    query="good cafes",
                    user_context="vegetarian, budget traveller",
                )
            )

        call_args = fake_genai.Client.return_value.models.generate_content.call_args
        prompt = call_args.kwargs.get("contents") or call_args[1].get("contents") or call_args[0][1]
        assert "vegetarian" in str(prompt)
        assert "good cafes" in str(prompt)


# ── _classify_error ────────────────────────────────────────────────────────────


class TestClassifyError:
    def _classify(self, exc: Exception) -> str:
        from brain.travel.grounding.gemini_maps import _classify_error

        return _classify_error(exc)

    def test_auth_error(self):
        assert self._classify(RuntimeError("403 permission denied")) == "auth_error"

    def test_rate_limit(self):
        assert self._classify(RuntimeError("429 quota exceeded")) == "rate_limit"

    def test_timeout(self):
        assert self._classify(RuntimeError("request timed out")) == "timeout"

    def test_unavailable(self):
        assert self._classify(RuntimeError("503 service unavailable")) == "unavailable"

    def test_import_error(self):
        assert self._classify(ImportError("module not found")) == "dependency_missing"

    def test_none(self):
        from brain.travel.grounding.gemini_maps import _classify_error

        assert _classify_error(None) == "unknown"


# ── Config ─────────────────────────────────────────────────────────────────────


class TestMapsGroundingSettings:
    def test_defaults(self):
        from brain.config import MapsGroundingSettings

        s = MapsGroundingSettings()
        assert s.provider == "gemini_api"
        assert s.model == "gemini-2.5-flash"
        assert s.enable_widget is False
        assert s.cache_ttl_seconds == 21600
        assert s.timeout_seconds == 30
        assert s.max_retries == 2

    def test_from_env(self, monkeypatch):
        from brain.config import MapsGroundingSettings

        monkeypatch.setenv("SB_TRAVEL_MAPS_GROUNDING_PROVIDER", "vertex_ai")
        monkeypatch.setenv("SB_TRAVEL_MAPS_GROUNDING_MODEL", "gemini-2.0-flash")
        monkeypatch.setenv("SB_TRAVEL_MAPS_GROUNDING_ENABLE_WIDGET", "true")
        monkeypatch.setenv("SB_TRAVEL_MAPS_GROUNDING_CACHE_TTL_SECONDS", "7200")
        monkeypatch.setenv("SB_TRAVEL_MAPS_GROUNDING_TIMEOUT_SECONDS", "60")
        monkeypatch.setenv("SB_TRAVEL_MAPS_GROUNDING_MAX_RETRIES", "4")

        s = MapsGroundingSettings.from_env()
        assert s.provider == "vertex_ai"
        assert s.model == "gemini-2.0-flash"
        assert s.enable_widget is True
        assert s.cache_ttl_seconds == 7200
        assert s.timeout_seconds == 60
        assert s.max_retries == 4

    def test_in_settings_object(self):
        from brain.config import Settings

        s = Settings()
        assert hasattr(s, "maps_grounding")
        assert s.maps_grounding.model == "gemini-2.5-flash"


# ── Integration: TravelConciergeService ───────────────────────────────────────


class TestConciergeGroundingIntegration:
    """Verify that TravelConciergeService.plan() includes grounding data when
    a geo-intent query is provided, and does NOT crash if grounding fails."""

    def _make_service(self, grounder=None, tmp_path: Path | None = None):
        from brain.travel.concierge.service import TravelConciergeService
        from brain.travel.concierge.session_store import ConciergeSessionStore

        assistant = MagicMock()
        assistant.answer_cognitive.return_value = {
            "intent": "trip_plan",
            "summary": "A great trip",
            "recommendations": [],
            "confidence": 0.9,
        }

        # Use a real file-backed SQLite so the schema persists across connections
        db_path = (
            (tmp_path / "sessions.db") if tmp_path else Path("/tmp/_test_concierge_grounding.db")
        )
        store = ConciergeSessionStore(db_path)
        return TravelConciergeService(
            assistant=assistant,
            session_store=store,
            grounder=grounder,
        )

    def test_plan_includes_grounding_for_geo_query(self, tmp_path):
        from brain.travel.grounding.gemini_maps import GeminiMapsGrounder
        from brain.travel.grounding.types import MapsGroundingResponse, GroundingCitation

        # Create a grounder that returns a canned grounding response
        grounder = MagicMock(spec=GeminiMapsGrounder)
        grounder.ground.return_value = MapsGroundingResponse(
            text="Top cafes: Blue Tokai, Third Wave",
            grounded=True,
            citations=[GroundingCitation(title="Blue Tokai", uri="http://example.com")],
            model="gemini-2.5-flash",
            provider="gemini_api",
        )

        svc = self._make_service(grounder=grounder, tmp_path=tmp_path)
        result = svc.plan("Best cafes near Connaught Place in Delhi", user_id="testuser")

        # Grounding should be attached
        assert "maps_grounding" in result
        mg = result["maps_grounding"]
        assert mg["grounded"] is True
        assert len(mg["citations"]) == 1

    def test_plan_skips_grounding_for_non_geo_query(self, tmp_path):
        from brain.travel.grounding.gemini_maps import GeminiMapsGrounder

        grounder = MagicMock(spec=GeminiMapsGrounder)
        svc = self._make_service(grounder=grounder, tmp_path=tmp_path)

        result = svc.plan(
            "Book a flight from Delhi to Mumbai for next Friday",
            user_id="testuser",
        )

        # Grounding NOT triggered (no geo intent), so grounder not called
        assert grounder.ground.call_count == 0
        assert "maps_grounding" not in result

    def test_plan_does_not_crash_if_grounding_raises(self, tmp_path):
        from brain.travel.grounding.gemini_maps import GeminiMapsGrounder

        grounder = MagicMock(spec=GeminiMapsGrounder)
        grounder.ground.side_effect = RuntimeError("Simulated API failure")

        svc = self._make_service(grounder=grounder, tmp_path=tmp_path)
        # Should complete without raising
        result = svc.plan("Restaurants near India Gate", user_id="testuser")
        # Maps grounding silently absent (error swallowed gracefully)
        assert "maps_grounding" not in result

    def test_plan_does_not_crash_when_grounder_is_none(self, tmp_path):
        # grounder=None means "grounding explicitly disabled" — service should still work
        svc = self._make_service(grounder=None, tmp_path=tmp_path)
        result = svc.plan("Cafes near Bandra", user_id="testuser")
        assert "summary" in result
        # Grounding disabled — key absent
        assert "maps_grounding" not in result
