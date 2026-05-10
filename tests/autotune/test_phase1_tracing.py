"""Phase 1 smoke tests — OTEL tracing integration.

Verifies:
1. Legacy span() context manager still works (backward compat)
2. init_tracing() with SB_TRACING_ENABLED=false returns NoopProvider
3. init_tracing() in dev mode returns a real OTEL TracerProvider
4. get_tracer() returns a usable tracer (spans can be created and attributed)
5. _NoopSpan absorbs all attribute calls without raising
6. AgentHarness accepts prompt_id / prompt_version kwargs
7. _generate_with_span and _set_llm_span_* helpers exist and are importable
8. Semantic attribute constants are available from openinference
"""

from __future__ import annotations

import importlib


# ---------------------------------------------------------------------------
# 1. Legacy shim
# ---------------------------------------------------------------------------


def test_legacy_span_backward_compat():
    from brain.obs.tracing import span, Span

    with span("test.op", trace_id="abc") as s:
        pass

    assert isinstance(s, Span)
    assert s.trace_id == "abc"
    assert s.span_id is not None
    assert s.duration_ms >= 0
    assert s.ended_at is not None


def test_legacy_span_no_trace_id():
    from brain.obs.tracing import span

    with span("anon.op") as s:
        pass

    assert len(s.trace_id) == 32  # uuid4().hex


# ---------------------------------------------------------------------------
# 2. init_tracing disabled
# ---------------------------------------------------------------------------


def test_init_tracing_disabled(monkeypatch):
    monkeypatch.setenv("SB_TRACING_ENABLED", "false")

    # Force reimport so env var is re-read
    import brain.obs.tracing as mod

    importlib.reload(mod)

    result = mod.init_tracing()
    assert isinstance(result, mod._NoopProvider)

    # Cleanup — restore default
    monkeypatch.setenv("SB_TRACING_ENABLED", "true")
    importlib.reload(mod)


# ---------------------------------------------------------------------------
# 3 & 4. Real TracerProvider + get_tracer
# ---------------------------------------------------------------------------


def test_init_tracing_dev_mode():
    """init_tracing(dev_mode=True) should return a real OTEL TracerProvider."""
    from opentelemetry.sdk.trace import TracerProvider
    import brain.obs.tracing as mod

    # Reset global provider so init_tracing is not a no-op
    from opentelemetry import trace as otel_trace

    otel_trace._TRACER_PROVIDER = None  # type: ignore[attr-defined]

    provider = mod.init_tracing(
        dev_mode=True,
        project_name="sb-test",
        endpoint="http://localhost:6006/v1/traces",
    )
    assert isinstance(provider, TracerProvider)


def test_get_tracer_returns_usable_tracer():
    from brain.obs.tracing import get_tracer

    tracer = get_tracer("secondbrain.test")
    assert tracer is not None

    # Must be usable as a context manager for spans
    with tracer.start_as_current_span("unit.test.span") as s:
        s.set_attribute("test.key", "hello")


# ---------------------------------------------------------------------------
# 5. NoopSpan absorbs all calls
# ---------------------------------------------------------------------------


def test_noop_span_absorbs_all_calls():
    from brain.obs.tracing import _NoopSpan

    s = _NoopSpan()
    s.set_attribute("any.key", "value")
    s.set_attribute("numeric", 42)
    s.set_status(None)
    s.record_exception(ValueError("noop"))

    with _NoopSpan() as span:
        span.set_attribute("inside.with", True)


def test_noop_tracer_returns_noop_span():
    from brain.obs.tracing import _NoopTracer, _NoopSpan

    tracer = _NoopTracer()
    with tracer.start_as_current_span("noop.span") as s:
        assert isinstance(s, _NoopSpan)
        s.set_attribute("k", "v")


# ---------------------------------------------------------------------------
# 6. AgentHarness new constructor params
# ---------------------------------------------------------------------------


def test_agent_harness_accepts_prompt_metadata():
    """AgentHarness must accept prompt_id and prompt_version without raising."""
    import inspect
    from brain.agent.harness import AgentHarness

    sig = inspect.signature(AgentHarness.__init__)
    params = sig.parameters
    assert "prompt_id" in params, "prompt_id param missing from AgentHarness.__init__"
    assert "prompt_version" in params, "prompt_version param missing from AgentHarness.__init__"


# ---------------------------------------------------------------------------
# 7. Module-level helpers are importable
# ---------------------------------------------------------------------------


def test_harness_module_level_helpers():
    from brain.agent import harness

    assert hasattr(harness, "_TRACER"), "_TRACER missing"
    assert hasattr(harness, "_set_llm_span_input"), "_set_llm_span_input missing"
    assert hasattr(harness, "_set_llm_span_output"), "_set_llm_span_output missing"
    assert hasattr(harness.AgentHarness, "_generate_with_span"), "_generate_with_span missing"


def test_set_llm_span_helpers_do_not_raise_on_noop_span():
    from brain.agent.harness import _set_llm_span_input, _set_llm_span_output
    from brain.obs.tracing import _NoopSpan
    from brain.providers.base import ProviderResult

    noop = _NoopSpan()
    _set_llm_span_input(noop, model_name="gpt-4o-mini")
    _set_llm_span_output(
        noop,
        result=ProviderResult(text="Hello", input_tokens=10, output_tokens=5),
    )


# ---------------------------------------------------------------------------
# 8. OpenInference semantic conventions
# ---------------------------------------------------------------------------


def test_openinference_semconv_importable():
    from openinference.semconv.trace import SpanAttributes, OpenInferenceSpanKindValues

    assert SpanAttributes.LLM_MODEL_NAME == "llm.model_name"
    assert SpanAttributes.LLM_TOKEN_COUNT_PROMPT == "llm.token_count.prompt"
    assert SpanAttributes.LLM_TOKEN_COUNT_COMPLETION == "llm.token_count.completion"
    assert SpanAttributes.INPUT_VALUE == "input.value"
    assert SpanAttributes.OUTPUT_VALUE == "output.value"
    assert OpenInferenceSpanKindValues.LLM.value == "LLM"
    assert OpenInferenceSpanKindValues.RETRIEVER.value == "RETRIEVER"
    assert OpenInferenceSpanKindValues.CHAIN.value == "CHAIN"
    assert OpenInferenceSpanKindValues.TOOL.value == "TOOL"
