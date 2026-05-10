"""Tests for the responding_provider observability field on ProviderResult."""

from __future__ import annotations

from unittest.mock import MagicMock


from brain.providers.base import ProviderResult, StreamEvent
from brain.errors import ProviderUnavailableError


class TestRespondingProviderField:
    def test_provider_result_has_responding_provider(self):
        r = ProviderResult(text="hello")
        assert hasattr(r, "responding_provider")
        assert r.responding_provider == ""

    def test_stream_event_has_responding_provider(self):
        e = StreamEvent(type="text_delta", text="hi")
        assert hasattr(e, "responding_provider")
        assert e.responding_provider == ""

    def test_provider_result_responding_provider_settable(self):
        r = ProviderResult(text="answer", responding_provider="anthropic")
        assert r.responding_provider == "anthropic"


class TestProviderChainSetsRespondingProvider:
    """ProviderChain.generate() should set responding_provider on the result."""

    def _make_chain(self, provider_names: list[str], results: dict):
        """Build a ProviderChain with mock providers.

        Args:
            provider_names: List of provider names in chain order.
            results: Maps provider name → ProviderResult or Exception to raise.
        """
        from brain.providers import ProviderChain
        from brain.providers.base import LLMProvider

        mock_providers = []
        for name in provider_names:
            mp = MagicMock(spec=LLMProvider)
            mp.name = name
            outcome = results[name]
            if isinstance(outcome, Exception):
                mp.generate.side_effect = outcome
            else:
                mp.generate.return_value = outcome
            mock_providers.append(mp)

        return ProviderChain(mock_providers)

    def test_primary_provider_sets_responding_provider(self):
        result = ProviderResult(text="from-primary")
        chain = self._make_chain(
            ["anthropic", "openai"], {"anthropic": result, "openai": ProviderResult()}
        )
        out = chain.generate(messages=[], tools=[])
        assert out.responding_provider == "anthropic"

    def test_fallback_provider_sets_responding_provider(self):
        result = ProviderResult(text="from-fallback")
        chain = self._make_chain(
            ["anthropic", "openai"],
            {
                "anthropic": ProviderUnavailableError("down", provider="anthropic"),
                "openai": result,
            },
        )
        out = chain.generate(messages=[], tools=[])
        assert out.responding_provider == "openai"
        assert out.degraded is True

    def test_single_provider_sets_responding_provider(self):
        result = ProviderResult(text="solo")
        chain = self._make_chain(["anthropic"], {"anthropic": result})
        out = chain.generate(messages=[], tools=[])
        assert out.responding_provider == "anthropic"

    def test_responding_provider_not_overwritten_if_already_set(self):
        """If a provider already sets responding_provider, chain respects it."""
        result = ProviderResult(text="answer", responding_provider="custom-sub-provider")
        chain = self._make_chain(["anthropic"], {"anthropic": result})
        out = chain.generate(messages=[], tools=[])
        # Chain should not overwrite a non-empty responding_provider
        assert out.responding_provider == "custom-sub-provider"

    def test_provider_failures_recorded_alongside_responding(self):
        result = ProviderResult(text="ok")
        chain = self._make_chain(
            ["a", "b", "c"],
            {
                "a": ProviderUnavailableError("down", provider="a"),
                "b": ProviderUnavailableError("down", provider="b"),
                "c": result,
            },
        )
        out = chain.generate(messages=[], tools=[])
        assert out.responding_provider == "c"
        assert len(out.provider_failures) == 2
        assert out.degraded is True
