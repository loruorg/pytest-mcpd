"""Turns the runs of a dataset into an experiment, and compares it with the one of the session before."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from mcpd import Correlation, Experiment, ExperimentStatus, Mcpd

from .api import request
from .dataset import upload

__all__ = ["PASSED", "Plan", "ScorerChange", "experiment_id", "finish"]

#: The scorer that says whether the test of a case passed.
PASSED = "test_passed"


def experiment_id(session: str, test: str) -> str:
    """The same id in each worker of a session, so that none has to ask another one."""
    return hashlib.sha256(f"{session} {test}".encode()).hexdigest()[:32]


@dataclass(frozen=True)
class Plan:
    """An experiment as its runs describe it. It crosses from a worker to the main process as plain values."""

    id: str
    name: str
    dataset: str
    path: str | None
    scorers: tuple[str, ...]
    project: str

    def dump(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "dataset": self.dataset,
            "path": self.path,
            "scorers": list(self.scorers),
            "project": self.project,
        }

    @classmethod
    def load(cls, values: dict[str, Any]) -> Plan:
        return cls(**{**values, "scorers": tuple(values["scorers"])})


@dataclass(frozen=True)
class ScorerChange:
    scorer: str
    mean: float
    count: int
    #: The mean of the session before. None in the first one.
    before: float | None = None
    decidable: bool = False
    regressed: bool = False


def _previous(client: Mcpd, plan: Plan) -> str | None:
    """The newest earlier experiment of the same test on the same dataset."""
    found = request(client, "GET", "experiments", params={"project": plan.project})
    earlier = [
        one
        for one in found
        if one["dataset_id"] == plan.dataset
        and one["name"] == plan.name
        and one["experiment_id"] != plan.id
        and one["status"] == ExperimentStatus.SUCCEEDED.value
    ]
    newest = max(earlier, key=lambda one: one.get("started_at") or "", default=None)
    return None if newest is None else str(newest["experiment_id"])


def finish(client: Mcpd, plan: Plan, runs: int, started: datetime) -> list[ScorerChange]:
    """Create the experiment for runs that are in mcpd already, score them and compare."""
    if plan.path is not None:
        upload(client, plan.project, Path(plan.path))
    previous = _previous(client, plan)
    experiment = Experiment(
        experiment_id=plan.id,
        name=plan.name,
        dataset_id=plan.dataset,
        status=ExperimentStatus.RUNNING,
        item_count=runs,
        correlation=Correlation(project=plan.project),
        started_at=started,
        scorers=list(plan.scorers) or None,
        baseline_id=previous,
    )
    client.create_experiment(experiment)
    if plan.scorers:
        client.score_experiment(plan.id, plan.scorers, project=plan.project)
    results = client.experiment_results(plan.id, project=plan.project)
    experiment.status = ExperimentStatus.SUCCEEDED
    experiment.finished_at = datetime.now(timezone.utc)
    experiment.summary = {scorer.scorer_id: scorer.mean for scorer in results.scorers}
    client.create_experiment(experiment)

    compared: dict[str, Any] = {}
    if previous is not None:
        answer = request(
            client,
            "GET",
            "experiments/compare",
            params={"project": plan.project, "baseline": previous, "candidate": plan.id},
        )
        compared = {row["scorer_id"]: row for row in answer["scorers"]}
    changes = []
    for scorer in results.scorers:
        row = compared.get(scorer.scorer_id, {})
        changes.append(
            ScorerChange(
                scorer=scorer.scorer_id,
                mean=scorer.mean,
                count=scorer.n,
                before=row.get("baseline_mean"),
                decidable=row.get("decidable", False),
                regressed=row.get("regressed", False),
            )
        )
    return changes
