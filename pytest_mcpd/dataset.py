"""The cases of a dataset, from a file next to the tests or from mcpd."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from mcpd import DatasetItem, Mcpd
from mcpd.transport import McpdError

from .api import request

__all__ = ["ARGUMENT", "MARKER", "Dataset", "read_dataset", "upload"]

MARKER = "mcpd_dataset"
#: The argument of a test that takes a case.
ARGUMENT = "case"
MAX_CASES = 5000


@dataclass(frozen=True)
class Dataset:
    id: str
    #: The file with the cases. None for a dataset that is in mcpd only.
    path: Path | None
    scorers: tuple[str, ...]
    #: None when the dataset is in mcpd and mcpd is not configured.
    cases: tuple[DatasetItem, ...] | None


def _file_cases(path: Path) -> tuple[DatasetItem, ...]:
    cases = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            cases.append(
                DatasetItem(
                    item_id=str(row.get("item_id") or f"case-{number}"),
                    dataset_id=path.stem,
                    input=row["input"],
                    expected=row.get("expected"),
                    metadata=row.get("metadata"),
                )
            )
        except (ValueError, KeyError, AttributeError) as error:
            raise pytest.UsageError(
                f'{path}:{number} is not a case. A line is JSON with an "input", and may have '
                f'"expected", "item_id" and "metadata".'
            ) from error
    if not cases:
        raise pytest.UsageError(f"{path} has no cases.")
    names = [case.item_id for case in cases]
    twice = sorted({name for name in names if names.count(name) > 1})
    if twice:
        raise pytest.UsageError(f"{path} has more than one case with the item_id {', '.join(twice)}.")
    return tuple(cases)


def read_dataset(marker: pytest.Mark, folder: Path, client: Mcpd | None) -> Dataset:
    """What `@pytest.mark.mcpd_dataset("questions.jsonl", scorers=["exact_match"])` names."""
    if len(marker.args) != 1 or not isinstance(marker.args[0], str) or set(marker.kwargs) - {"scorers"}:
        raise pytest.UsageError(
            f"{MARKER} takes a file or the id of a dataset, and scorers: "
            f'@pytest.mark.{MARKER}("questions.jsonl", scorers=["exact_match"]).'
        )
    source, scorers = marker.args[0], tuple(marker.kwargs.get("scorers", ()))
    if source.endswith(".jsonl"):
        path = folder / source
        if not path.is_file():
            raise pytest.UsageError(f"{MARKER} names {path}, and that file does not exist.")
        return Dataset(path.stem, path, scorers, _file_cases(path))
    if client is None:
        return Dataset(source, None, scorers, None)
    try:
        cases = client.list_dataset_items(source, limit=MAX_CASES)
    except McpdError as error:
        raise pytest.UsageError(f"The dataset {source} could not be read from mcpd: {error}") from error
    if not cases:
        raise pytest.UsageError(f"The dataset {source} in mcpd has no cases.")
    return Dataset(source, None, scorers, tuple(sorted(cases, key=lambda case: case.item_id)))


def upload(client: Mcpd, project: str, path: Path) -> None:
    """Put the cases of a file in mcpd, so that its scorers can read the expected answers."""
    request(
        client,
        "POST",
        "datasets",
        body={
            "dataset_id": path.stem,
            "name": path.stem,
            "item_count": 0,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "correlation": {"project": project},
        },
    )
    items: list[dict[str, Any]] = [
        {
            "item_id": case.item_id,
            "dataset_id": path.stem,
            "input": case.input,
            "expected": case.expected,
            "metadata": case.metadata,
        }
        for case in _file_cases(path)
    ]
    request(client, "POST", f"datasets/{path.stem}/items", params={"project": project}, body=items)
