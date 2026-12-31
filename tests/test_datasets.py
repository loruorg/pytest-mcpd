"""Datasets as test cases, and the session as an experiment."""

from __future__ import annotations

import json

import pytest
from mcpd import ExperimentStatus, Mcpd, SpanStatus

from pytest_mcpd.api import request

from .conftest import start_daemon

CASES = [
    {"item_id": f"order-{number}", "input": f"Where is order {number}?", "expected": f"Order {number} is on its way."}
    for number in range(20)
]

TEST = """
    import os
    import pytest
    from agent import answer

    WRONG = int(os.environ.get("WRONG", "0"))

    @pytest.mark.mcpd_dataset("{source}", scorers=["exact_match"])
    def test_orders(case, mcpd_run):
        number = int(case.item_id.partition("-")[2])
        reply = answer(case.input, "I do not know." if number < WRONG else case.expected)
        mcpd_run.set_output(reply)
        assert reply == case.expected
"""


def write_cases(pytester: pytest.Pytester) -> None:
    pytester.makefile(".jsonl", orders="\n".join(json.dumps(case) for case in CASES))


def session(pytester: pytest.Pytester, *arguments: str) -> pytest.RunResult:
    return pytester.runpytest_subprocess("-p", "no:randomly", *arguments, timeout=90)


@pytest.mark.parametrize("workers", [(), ("-n", "3")], ids=["one process", "xdist"])
def test_a_file_becomes_cases_and_an_experiment(
    pytester: pytest.Pytester, reader: Mcpd, workers: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_cases(pytester)
    pytester.makepyfile(TEST.format(source="orders.jsonl"))
    first = session(pytester, *workers)
    first.assert_outcomes(passed=20)
    first.stdout.re_match_lines(
        [
            r"20 runs, 22,000 tokens, .*",
            r"Experiment test_orders on orders, 20 cases",
            r"  exact_match +1\.000$",
            r"  test_passed +1\.000$",
        ]
    )
    monkeypatch.setenv("WRONG", "12")
    second = session(pytester, *workers)
    second.assert_outcomes(passed=8, failed=12)
    second.stdout.re_match_lines(
        [
            r"  exact_match +0\.400, was 1\.000: regressed",
            r"  test_passed +0\.400, was 1\.000: regressed",
        ]
    )

    experiments = request(reader, "GET", "experiments", params={"project": reader.project})
    assert len(experiments) == 2
    assert {one["status"] for one in experiments} == {ExperimentStatus.SUCCEEDED.value}
    newest = max(experiments, key=lambda one: one["started_at"])
    assert newest["baseline_id"] == min(experiments, key=lambda one: one["started_at"])["experiment_id"]
    results = reader.experiment_results(newest["experiment_id"])
    items = {item.item_id: item for item in results.items}
    assert set(items) == {case["item_id"] for case in CASES}
    assert items["order-3"].status is SpanStatus.ERROR
    assert items["order-3"].scores == {"exact_match": 0.0, "test_passed": 0.0}
    assert items["order-15"].expected == "Order 15 is on its way."


def test_a_dataset_in_mcpd(pytester: pytest.Pytester, reader: Mcpd) -> None:
    dataset = f"in-mcpd-{reader.project}"
    request(
        reader,
        "POST",
        "datasets",
        body={
            "dataset_id": dataset,
            "name": "Orders",
            "item_count": 0,
            "created_at": "2026-01-01T00:00:00Z",
            "correlation": {"project": reader.project},
        },
    )
    request(
        reader,
        "POST",
        f"datasets/{dataset}/items",
        params={"project": reader.project},
        body=[{**case, "dataset_id": dataset} for case in CASES[:3]],
    )
    pytester.makepyfile(TEST.format(source=dataset))
    result = session(pytester, "-v")
    result.assert_outcomes(passed=3)
    result.stdout.fnmatch_lines(["*::test_orders?order-0? PASSED*", "Experiment test_orders on in-mcpd-*, 3 cases"])


def test_without_mcpd_a_file_still_works(pytester: pytest.Pytester) -> None:
    write_cases(pytester)
    pytester.makepyfile("""
        import pytest

        @pytest.mark.mcpd_dataset("orders.jsonl")
        def test_file(case, mcpd_run):
            mcpd_run.set_output("x")
            assert case.input

        @pytest.mark.mcpd_dataset("orders")
        def test_in_mcpd(case):
            assert False
    """)
    result = session(pytester, "-rs")
    result.assert_outcomes(passed=20, skipped=1)
    result.stdout.fnmatch_lines(["*mcpd is not configured, and the dataset orders is there*"])
    result.stdout.no_fnmatch_line("Experiment*")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "*has no cases*"),
        ('{"question": "?"}', "*orders.jsonl:1 is not a case*"),
        ('{"input": 1, "item_id": "a"}\n{"input": 2, "item_id": "a"}', "*more than one case with the item_id a*"),
    ],
)
def test_a_wrong_file_says_what_is_wrong(pytester: pytest.Pytester, content: str, message: str) -> None:
    pytester.makefile(".jsonl", orders=content)
    pytester.makepyfile("""
        import pytest

        @pytest.mark.mcpd_dataset("orders.jsonl")
        def test_file(case):
            pass
    """)
    result = session(pytester)
    assert result.ret != 0
    result.stdout.fnmatch_lines([message])


def test_the_marker_needs_the_argument(pytester: pytest.Pytester) -> None:
    write_cases(pytester)
    pytester.makepyfile("""
        import pytest

        @pytest.mark.mcpd_dataset("orders.jsonl")
        def test_file():
            pass
    """)
    session(pytester).stdout.fnmatch_lines(["*needs the argument case*"])


def test_a_key_that_only_sends_still_gives_the_links(
    pytester: pytest.Pytester,
    reader: Mcpd,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process, endpoint = start_daemon(
        tmp_path_factory.mktemp("scopes"), "--ingest-key", "sends", "--read-key", "reads", "--write-key", "writes"
    )
    try:
        monkeypatch.setenv("MCPD_ENDPOINT", endpoint)
        monkeypatch.setenv("MCPD_API_KEY", "sends")
        monkeypatch.setenv("WRONG", "1")
        write_cases(pytester)
        pytester.makepyfile(TEST.format(source="orders.jsonl"))
        result = session(pytester)
        result.assert_outcomes(passed=19, failed=1)
        result.stdout.re_match_lines(
            [
                r"20 runs\. Set MCPD_READ_KEY to see tokens and cost\.",
                r"FAILED .*test_orders\[order-0\]",
                rf"  {endpoint}/app\?project={reader.project}&trace=[0-9a-f]{{32}}",
                r"Experiment test_orders on orders, 20 cases",
                r"  not recorded: set MCPD_READ_KEY and MCPD_WRITE_KEY",
            ]
        )
        assert len(Mcpd(endpoint, api_key="reads", project=reader.project).list_traces().traces) == 20

        # The hosted mcpd gives each key one scope, so all three together record the experiment.
        monkeypatch.setenv("MCPD_READ_KEY", "reads")
        monkeypatch.setenv("MCPD_WRITE_KEY", "writes")
        result = session(pytester)
        result.stdout.re_match_lines(
            [
                r"20 runs, 22,000 tokens, \$",
                r"Experiment test_orders on orders, 20 cases",
                r"  exact_match +0\.950",
            ]
        )
    finally:
        process.terminate()
        process.wait(10)
