"""One test as one run.

The test opens no span at its start. Its ids exist, and an agent that records something while the test runs
becomes a part of it. Only then is the test itself written, at its end, so a test without an agent leaves nothing
in mcpd.
"""

from __future__ import annotations

import contextvars
import functools
import time
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlencode

from mcpd import (
    Correlation,
    Mcpd,
    ScoreSource,
    SpanError,
    SpanKind,
    SpanRecord,
    SpanStatus,
    TraceContext,
    format_traceparent,
    new_span_id,
    new_trace_id,
)
from mcpd.context import EPOCH, nanotime
from mcpd.testing import TestClient

__all__ = ["AgentRun", "active_run", "adopt_clients"]

HOSTED_API = "https://api.mcpd.sh"
HOSTED_APP = "https://mcpd.sh"
#: The attribute that ties a run to the case of a dataset that it answered.
DATASET_ITEM_ATTRIBUTE = "mcpd.dataset_item_id"
MAX_ERROR = 2000

#: The run of the test that is running now. A task or a coroutine of the test sees it too.
active_run: contextvars.ContextVar[AgentRun | None] = contextvars.ContextVar("mcpd_test_run", default=None)


class AgentRun:
    """What the `mcpd_run` fixture gives a test: the run that mcpd keeps of it."""

    def __init__(self, name: str, nodeid: str, session: str, client: Mcpd | None) -> None:
        self.name = name
        #: The id of the run. The spans of the agent carry it too.
        self.trace_id: str = new_trace_id()
        self._nodeid = nodeid
        self._session = session
        self.span_id: str = new_span_id()
        #: The client of the plugin. None when mcpd is not configured.
        self._client = client
        self._used = False
        self._start_ns = time.time_ns()
        self._end_ns = self._start_ns
        self._input: Any = None
        self._output: Any = None
        self._tags: list[str] = ["pytest"]
        self._scores: list[dict[str, Any]] = []
        self.experiment_id: str | None = None
        self.item_id: str | None = None

    # -- for a test ------------------------------------------------------------

    def score(self, name: str, value: float, *, min: float = 0.0, max: float = 1.0, reason: str | None = None) -> None:
        """Score the answer of the agent. `min` and `max` are the scale of the value."""
        self._used = True
        self._scores.append({"scorer_id": name, "value": float(value), "min": min, "max": max, "reason": reason})

    def tag(self, *tags: str) -> None:
        """Add tags to the run, to find it by them in mcpd."""
        self._used = True
        self._tags += [tag for tag in tags if tag not in self._tags]

    def set_input(self, value: Any) -> None:
        """Set what the agent was asked. The case of a dataset sets it by itself."""
        self._used = True
        self._input = value

    def set_output(self, value: Any) -> None:
        """Set what the agent answered. The scorers of a dataset read it."""
        self._used = True
        self._output = value

    @property
    def traceparent(self) -> str:
        """The W3C header that makes an agent in another process a part of this run."""
        self._used = True
        return format_traceparent(TraceContext(self.trace_id, self.span_id, True))

    @property
    def url(self) -> str:
        """The page of the run in mcpd."""
        return "" if self._client is None else run_url(self._client.endpoint, self._client.project, self.trace_id)

    # -- for the plugin --------------------------------------------------------

    def adopt(self, client: Mcpd) -> None:
        """Take note of a client that records a part of the run.

        The run goes where the agent sends its spans, so the first client also writes the run itself: the
        agent can have a project or a key of its own.
        """
        if not self._used or self._client is None:
            self._client = client
        self._used = True

    def use(self) -> None:
        self._used = True

    @property
    def used(self) -> bool:
        return self._used and self._client is not None

    def begin(self) -> None:
        self._start_ns = time.time_ns()

    def end(self) -> None:
        self._end_ns = time.time_ns()

    def set_case(self, experiment_id: str, item_id: str, value: Any) -> None:
        self.experiment_id = experiment_id
        self.item_id = item_id
        self._input = value
        self._used = True

    def write(self, status: SpanStatus, error: tuple[str, str] | None) -> dict[str, Any]:
        """Queue the run and its scores. Answers what the summary needs to know of it."""
        client = self._client
        assert client is not None
        failure = None
        if error is not None:
            kind, message = error
            # The message of an assertion repeats the answer of the agent.
            failure = SpanError(message=message[:MAX_ERROR] if client.capture_payloads else kind, kind=kind)
        client.record(
            SpanRecord(
                trace_id=self.trace_id,
                span_id=self.span_id,
                name=self.name,
                kind=SpanKind.AGENT_RUN,
                status=status,
                start_time=nanotime(self._start_ns),
                end_time=nanotime(self._end_ns),
                duration_ns=self._end_ns - self._start_ns,
                is_root=True,
                is_event=False,
                input=self._input,
                output=self._output,
                attributes=None if self.item_id is None else {DATASET_ITEM_ATTRIBUTE: self.item_id},
                metadata={"test": self._nodeid},
                tags=self._tags,
                error=failure,
                correlation=Correlation(project=client.project, run_id=self._session, experiment_id=self.experiment_id),
                received_at=EPOCH,
            )
        )
        source = ScoreSource.OFFLINE if self.experiment_id is None else ScoreSource.EXPERIMENT
        for score in self._scores:
            client.score(
                **score, trace_id=self.trace_id, source=source, run_id=self._session, experiment_id=self.experiment_id
            )
        return {"trace_id": self.trace_id, "endpoint": client.endpoint, "project": client.project}


def run_url(endpoint: str, project: str, trace_id: str) -> str:
    hosted = endpoint == HOSTED_API
    # A key of the hosted mcpd has its project, so "default" there only says that nobody named it.
    query = {"trace": trace_id} if hosted and project == "default" else {"project": project, "trace": trace_id}
    return f"{HOSTED_APP if hosted else endpoint}/app?{urlencode(query)}"


def _joins(client: Mcpd) -> bool:
    """Whether a client sends to mcpd. One that a unit test reads back keeps its spans to itself."""
    return client.enabled and not isinstance(client, TestClient)


def adopt_clients(seen: Callable[[Mcpd], None]) -> Callable[[], None]:
    """Make each run and each outermost span of the SDK a part of the test around it.

    `Mcpd.trace` opens a new run on purpose, so without this an agent in a test would leave a run of its own beside
    the one of the test. Answers the function that puts the two methods back.
    """
    trace, span = Mcpd.trace, Mcpd.span

    def join(client: Mcpd, fields: dict[str, Any], opens_run: bool) -> None:
        run = active_run.get()
        if run is None or fields.keys() & {"traceparent", "parent"} or not _joins(client):
            return
        around = client.current_span()
        if around is None:
            run.adopt(client)
            fields["traceparent"] = run.traceparent
        elif opens_run and around.trace_id == run.trace_id:
            fields["parent"] = around
        else:
            return
        seen(client)

    @functools.wraps(trace)
    def joined_trace(self: Mcpd, name: str, kind: SpanKind | str = SpanKind.AGENT_RUN, **fields: Any) -> Any:
        join(self, fields, opens_run=True)
        return trace(self, name, kind, **fields)

    @functools.wraps(span)
    def joined_span(self: Mcpd, name: str, kind: SpanKind | str = SpanKind.GENERIC, **fields: Any) -> Any:
        join(self, fields, opens_run=False)
        return span(self, name, kind, **fields)

    methods: Mapping[str, Any] = {"trace": joined_trace, "span": joined_span}
    for method, replacement in methods.items():
        setattr(Mcpd, method, replacement)

    def restore() -> None:
        Mcpd.trace = trace  # type: ignore[method-assign]
        Mcpd.span = span  # type: ignore[method-assign]

    return restore
