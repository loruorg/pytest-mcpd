"""Run it with `pytest examples`. The test of the unknown order fails on purpose."""

import pytest
from mcpd import DatasetItem
from support_agent import answer

from pytest_mcpd import AgentRun


def test_unknown_order(mcpd_run: AgentRun) -> None:
    reply = answer("Where is order 9999?")
    mcpd_run.set_output(reply)
    mcpd_run.tag("orders")
    assert "confirmation mail" in reply


@pytest.mark.mcpd_dataset("questions.jsonl", scorers=["exact_match"])
def test_questions(case: DatasetItem, mcpd_run: AgentRun) -> None:
    reply = answer(case.input)
    mcpd_run.set_output(reply)
    assert reply == case.expected
