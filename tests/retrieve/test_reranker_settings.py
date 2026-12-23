"""The reranker settings do what they say."""

from __future__ import annotations

import pytest

from brain.config import get_settings
from brain.config_types_core import RetrievalSettings
from brain.retrieve.reranker import configured_reranker
from brain.runtime.service_factory import get_retriever

LOCAL = "cross-encoder/ms-marco-MiniLM-L-6-v2"


@pytest.fixture(autouse=True)
def no_override(monkeypatch):
    monkeypatch.delenv("SB_RERANKER", raising=False)


def test_the_environment_beats_the_settings(monkeypatch):
    monkeypatch.setenv("SB_RERANKER", "Voyage")

    assert configured_reranker(RetrievalSettings(reranker_kind="cohere")) == ("voyage", None)


def test_an_api_reranker_is_not_given_the_local_models_name():
    settings = RetrievalSettings(reranker_kind="cohere")
    assert settings.reranker_model == LOCAL

    assert configured_reranker(settings) == ("cohere", None)


def test_a_model_the_user_set_is_used_with_the_kind_it_was_set_for(monkeypatch):
    settings = RetrievalSettings(reranker_kind="cohere", reranker_model="rerank-v4")
    assert configured_reranker(settings) == ("cohere", "rerank-v4")

    monkeypatch.setenv("SB_RERANKER", "voyage")
    assert configured_reranker(settings) == ("voyage", None)


def test_off_means_off(test_env):
    get_settings().retrieval.reranker_enabled = False

    assert get_retriever().reranker is None


def test_the_default_is_the_local_reranker(test_env):
    assert get_retriever().reranker.model_name == LOCAL


@pytest.mark.parametrize("multiplier", [2, 10])
def test_the_multiplier_sets_how_many_candidates_are_judged(test_env, monkeypatch, multiplier):
    get_settings().retrieval.reranker_top_k_multiplier = multiplier
    retriever = get_retriever()
    asked: list[int] = []
    monkeypatch.setattr(
        retriever, "keyword_search", lambda query, top_k, **_: asked.append(top_k) or []
    )

    retriever.search("launch date", top_k=3)

    assert asked == [3 * multiplier]
