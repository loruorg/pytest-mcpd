"""Makes the OpenTelemetry spans of an agent a part of the test around it. OpenTelemetry is optional."""

from __future__ import annotations

import contextlib
import importlib
from collections.abc import Iterator
from typing import Any

from .run import AgentRun

__all__ = ["flush", "joined"]


def _optional(name: str) -> Any:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


context = _optional("opentelemetry.context")
trace = _optional("opentelemetry.trace")

#: The providers that already tell the plugin about their spans.
_watched: set[int] = set()
#: The runs of the tests that are running, by trace id.
_open_runs: dict[int, AgentRun] = {}


class _Watcher:
    """A span processor that notes which tests got a span."""

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        run = _open_runs.get(span.get_span_context().trace_id)
        if run is not None:
            run.use()

    def _on_ending(self, span: Any) -> None:
        pass

    def on_end(self, span: Any) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def _provider() -> Any:
    """The provider of an application that set OpenTelemetry up, or None."""
    provider = None if trace is None else trace.get_tracer_provider()
    return provider if hasattr(provider, "add_span_processor") else None


def _watch(provider: Any) -> None:
    if provider is not None and id(provider) not in _watched:
        _watched.add(id(provider))
        provider.add_span_processor(_Watcher())


@contextlib.contextmanager
def joined(run: AgentRun) -> Iterator[None]:
    """The run is the parent of each span that OpenTelemetry starts inside the block."""
    if trace is None:
        yield
        return
    before = _provider()
    _watch(before)
    trace_id = int(run.trace_id, 16)
    parent = trace.NonRecordingSpan(
        trace.SpanContext(
            trace_id=trace_id,
            span_id=int(run.span_id, 16),
            is_remote=True,
            trace_flags=trace.TraceFlags(trace.TraceFlags.SAMPLED),
        )
    )
    _open_runs[trace_id] = run
    token = context.attach(trace.set_span_in_context(parent))
    try:
        yield
    finally:
        context.detach(token)
        del _open_runs[trace_id]
        now = _provider()
        if now is not before:
            # The agent set OpenTelemetry up inside the test, and nobody watched its first spans.
            _watch(now)
            run.use()


def flush(timeout_seconds: float) -> None:
    provider = _provider()
    if provider is not None:
        with contextlib.suppress(Exception):
            provider.force_flush(int(timeout_seconds * 1000))
