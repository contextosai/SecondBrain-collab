"""Tests for brain.patterns.tracing — TracedPattern."""

from __future__ import annotations

from unittest.mock import MagicMock, patch


from brain.patterns.base import BasePattern, PatternResult, Step
from brain.patterns.tracing import TracedPattern, _NoopSpan, _NoopTracer, trace_pattern


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ok_pattern(answer: str = "done", steps: int = 2) -> BasePattern:
    p = MagicMock(spec=BasePattern)
    p.run.return_value = PatternResult(
        answer=answer,
        steps=[
            Step(index=i, thought=f"t{i}", action="a", action_input="x", observation="o")
            for i in range(steps)
        ],
        iterations=steps,
        ok=True,
    )
    return p


def _fail_pattern(error: str = "fail") -> BasePattern:
    p = MagicMock(spec=BasePattern)
    p.run.return_value = PatternResult(answer="", ok=False, error=error)
    return p


# ---------------------------------------------------------------------------
# _NoopTracer / _NoopSpan
# ---------------------------------------------------------------------------


class TestNoopInternals:
    def test_noop_span_context_manager(self):
        span = _NoopSpan()
        with span as s:
            assert s is span

    def test_noop_span_set_attribute_no_raise(self):
        _NoopSpan().set_attribute("key", "value")

    def test_noop_span_add_event_no_raise(self):
        _NoopSpan().add_event("my_event", attributes={"k": "v"})

    def test_noop_span_get_span_context_returns_none(self):
        assert _NoopSpan().get_span_context() is None

    def test_noop_tracer_returns_noop_span(self):
        tracer = _NoopTracer()
        ctx = tracer.start_as_current_span("test")
        with ctx as span:
            span.set_attribute("x", 1)  # should not raise


# ---------------------------------------------------------------------------
# TracedPattern — transparent proxy
# ---------------------------------------------------------------------------


class TestTracedPatternProxy:
    def test_forwards_run_to_inner(self):
        inner = _ok_pattern("hello")
        traced = TracedPattern(inner)
        result = traced.run("my task")
        inner.run.assert_called_once_with("my task")
        assert result.answer == "hello"

    def test_ok_result_preserved(self):
        traced = TracedPattern(_ok_pattern("answer"))
        result = traced.run("task")
        assert result.ok is True
        assert result.answer == "answer"

    def test_error_result_preserved(self):
        traced = TracedPattern(_fail_pattern("something failed"))
        result = traced.run("task")
        assert result.ok is False
        assert result.error == "something failed"

    def test_custom_name(self):
        traced = TracedPattern(_ok_pattern(), name="my_agent")
        assert traced._span_name == "my_agent"

    def test_default_name_is_class_name(self):
        inner = _ok_pattern()
        inner.__class__.__name__ = "MockPattern"
        traced = TracedPattern(inner)
        # _span_name based on inner's class
        assert traced._span_name  # non-empty

    def test_extra_attributes_stored(self):
        traced = TracedPattern(_ok_pattern(), attributes={"env": "test"})
        assert traced._attributes["env"] == "test"


# ---------------------------------------------------------------------------
# TracedPattern — tracing behaviour with mocked OTEL
# ---------------------------------------------------------------------------


class TestTracedPatternSpans:
    def _make_span(self) -> MagicMock:
        span = MagicMock()
        span.__enter__ = MagicMock(return_value=span)
        span.__exit__ = MagicMock(return_value=False)
        ctx = MagicMock()
        ctx.is_valid = True
        ctx.trace_id = 0xABCD1234
        ctx.span_id = 0x5678
        span.get_span_context.return_value = ctx
        return span

    def _make_tracer(self, span: MagicMock) -> MagicMock:
        tracer = MagicMock()
        tracer.start_as_current_span.return_value = span
        return tracer

    def test_span_name_used(self):
        span = self._make_span()
        tracer = self._make_tracer(span)
        inner = _ok_pattern()

        with patch("brain.patterns.tracing.get_tracer", return_value=tracer):
            TracedPattern(inner, name="test_agent").run("task")

        tracer.start_as_current_span.assert_called_once_with("test_agent")

    def test_span_attributes_set(self):
        span = self._make_span()
        tracer = self._make_tracer(span)
        inner = _ok_pattern("my answer", steps=3)

        with patch("brain.patterns.tracing.get_tracer", return_value=tracer):
            TracedPattern(inner).run("my task")

        calls = {c.args[0]: c.args[1] for c in span.set_attribute.call_args_list}
        assert calls.get("pattern.ok") is True
        assert calls.get("pattern.answer") == "my answer"
        assert calls.get("pattern.iterations") == 3
        assert calls.get("pattern.task") == "my task"

    def test_step_events_added(self):
        span = self._make_span()
        tracer = self._make_tracer(span)
        inner = _ok_pattern(steps=2)

        with patch("brain.patterns.tracing.get_tracer", return_value=tracer):
            TracedPattern(inner, record_steps=True).run("task")

        assert span.add_event.call_count == 2

    def test_record_steps_false_no_events(self):
        span = self._make_span()
        tracer = self._make_tracer(span)
        inner = _ok_pattern(steps=5)

        with patch("brain.patterns.tracing.get_tracer", return_value=tracer):
            TracedPattern(inner, record_steps=False).run("task")

        span.add_event.assert_not_called()

    def test_trace_id_injected_in_metadata(self):
        span = self._make_span()
        tracer = self._make_tracer(span)
        inner = _ok_pattern()

        with patch("brain.patterns.tracing.get_tracer", return_value=tracer):
            result = TracedPattern(inner).run("task")

        assert "trace_id" in result.metadata

    def test_error_result_sets_error_attribute(self):
        span = self._make_span()
        tracer = self._make_tracer(span)
        inner = _fail_pattern("boom")

        with patch("brain.patterns.tracing.get_tracer", return_value=tracer):
            TracedPattern(inner).run("task")

        calls = {c.args[0]: c.args[1] for c in span.set_attribute.call_args_list}
        assert calls.get("pattern.error") == "boom"

    def test_extra_attributes_set_on_span(self):
        span = self._make_span()
        tracer = self._make_tracer(span)
        inner = _ok_pattern()

        with patch("brain.patterns.tracing.get_tracer", return_value=tracer):
            TracedPattern(inner, attributes={"env": "prod", "team": "ml"}).run("task")

        calls = {c.args[0]: c.args[1] for c in span.set_attribute.call_args_list}
        assert calls.get("env") == "prod"
        assert calls.get("team") == "ml"

    def test_tracer_returns_noop_on_error(self):
        """If get_tracer returns a noop tracer, the inner pattern still runs."""
        inner = _ok_pattern("fallback answer")

        with patch("brain.patterns.tracing.get_tracer", return_value=_NoopTracer()):
            result = TracedPattern(inner).run("task")

        assert result.answer == "fallback answer"

    def test_no_otel_still_returns_result(self):
        """Without OTEL set up, TracedPattern uses the noop tracer — no crash."""
        inner = _ok_pattern("offline answer")
        result = TracedPattern(inner).run("task")
        assert result.answer == "offline answer"
        assert result.ok is True


# ---------------------------------------------------------------------------
# trace_pattern factory
# ---------------------------------------------------------------------------


class TestTracePatternFactory:
    def test_wraps_instance(self):
        inner = _ok_pattern("x")
        wrapped = trace_pattern(name="my_agent")(inner)
        assert isinstance(wrapped, TracedPattern)
        assert wrapped._span_name == "my_agent"

    def test_wrapped_instance_runs(self):
        inner = _ok_pattern("answer")
        wrapped = trace_pattern()(inner)
        result = wrapped.run("task")
        assert result.answer == "answer"
