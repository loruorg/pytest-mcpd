"""What pytest prints at its end: tokens, cost, the runs of the failed tests, and the experiments."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import pytest
from mcpd import Mcpd
from mcpd.transport import TransportError

from .api import McpdUnavailable
from .experiment import Plan, ScorerChange, finish
from .run import run_url

__all__ = ["Results"]

PAGE = 500
FORBIDDEN = 403


@dataclass
class _Experiment:
    plan: Plan
    runs: int = 0


@dataclass
class Results:
    """The runs of a session, collected in the main process."""

    session: str
    started: datetime
    runs: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    projects: dict[str, None] = field(default_factory=dict)
    experiments: dict[str, _Experiment] = field(default_factory=dict)

    def add(self, nodeid: str, failed: bool, written: dict[str, Any]) -> None:
        self.runs += 1
        self.projects[written["project"]] = None
        if failed:
            self.failed.append((nodeid, run_url(written["endpoint"], written["project"], written["trace_id"])))
        experiment = written.get("experiment")
        if experiment is not None:
            entry = self.experiments.setdefault(experiment["id"], _Experiment(Plan.load(experiment)))
            entry.runs += 1

    def _spent(self, client: Mcpd) -> tuple[int, float, int]:
        """The tokens, the cost and the runs that mcpd holds of this session."""
        tokens, cost, found = 0, 0.0, 0
        for project in self.projects:
            cursor = None
            while True:
                page = client.query_traces(
                    {"field": "run_id", "value": self.session}, project=project, limit=PAGE, cursor=cursor
                )
                for trace in page.traces:
                    found += 1
                    if trace.usage is not None:
                        used = trace.usage.total_tokens
                        if used is None:
                            used = (trace.usage.input_tokens or 0) + (trace.usage.output_tokens or 0)
                        tokens += used
                    if trace.cost is not None:
                        cost += trace.cost.total_cost or 0.0
                cursor = page.page.next_cursor
                if cursor is None:
                    break
        return tokens, cost, found

    def report(self, client: Mcpd, out: pytest.TerminalReporter) -> None:
        if self.runs == 0:
            return
        out.write_sep("=", "mcpd")
        try:
            tokens, cost, found = self._spent(client)
        except TransportError as error:
            if error.status != FORBIDDEN:
                out.write_line(f"mcpd could not be read: {error}", yellow=True)
                return
            # A key of the hosted mcpd has one scope, and the one that sends cannot read.
            out.write_line(f"{_runs(self.runs)}. Tokens and cost need a key that may also read.")
        else:
            if found < self.runs:
                out.write_line(f"{self.runs - found} of {self.runs} runs did not reach {client.endpoint}.", yellow=True)
            out.write_line(f"{_runs(found)}, {tokens:,} tokens, {_money(cost)}")
        for nodeid, url in self.failed:
            out.write_line(f"FAILED {nodeid}")
            out.write_line(f"  {url}")
        for entry in self.experiments.values():
            self._report_experiment(client, entry, out)

    def _report_experiment(self, client: Mcpd, entry: _Experiment, out: pytest.TerminalReporter) -> None:
        plan = entry.plan
        out.write_line(f"Experiment {plan.name} on {plan.dataset}, {entry.runs} cases")
        try:
            changes = finish(client, plan, entry.runs, self.started)
        except (TransportError, McpdUnavailable) as error:
            reason = "it needs a key that may also read and write" if error.status == FORBIDDEN else error
            out.write_line(f"  not recorded: {reason}", yellow=True)
            return
        width = max((len(change.scorer) for change in changes), default=0)
        for change in changes:
            out.write_line(f"  {change.scorer:<{width}}  {_reading(change)}", red=change.regressed)


def _runs(count: int) -> str:
    return f"{count} {'run' if count == 1 else 'runs'}"


def _money(value: float) -> str:
    """Two digits that say something, as in $12.50, $0.083 and $0.00012."""
    if value == 0 or value >= 1:
        return f"${value:.2f}"
    return f"${value:.{1 - math.floor(math.log10(value))}f}"


def _reading(change: ScorerChange) -> str:
    now = f"{change.mean:.3f}"
    if change.before is None:
        return now
    if change.regressed:
        verdict = "regressed"
    elif change.decidable:
        verdict = "no regression"
    else:
        verdict = "too few cases to decide"
    return f"{now}, was {change.before:.3f}: {verdict}"
