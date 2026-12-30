"""What becomes a run, and what a run holds. Each test runs pytest as a user does, in a process of its own."""

from __future__ import annotations

import time

import pytest
from mcpd import Mcpd, SpanStatus

from .conftest import AGENT, free_port, start_daemon


def run(pytester: pytest.Pytester, *arguments: str) -> pytest.RunResult:
    return pytester.runpytest_subprocess(*arguments, timeout=60)


def test_each_test_with_an_agent_is_one_run(pytester: pytest.Pytester, reader: Mcpd) -> None:
    pytester.makepyfile("""
        import pytest
        from agent import answer

        def test_good():
            assert answer("Where is order 7?") == "It arrives on Friday."

        def test_bad():
            assert answer("Where is order 8?") == "It arrives on Tuesday."

        def test_no_agent():
            assert 1 + 1 == 2

        def test_skipped_late():
            answer("Where is order 9?")
            pytest.skip("not today")

        @pytest.mark.xfail(reason="known")
        def test_known():
            assert answer("Where is order 10?") == "Never."
    """)
    result = run(pytester)
    result.assert_outcomes(passed=2, failed=1, skipped=1, xfailed=1)
    traces = {trace.name: trace for trace in reader.list_traces().traces}
    assert set(traces) == {"test_good", "test_bad", "test_skipped_late", "test_known"}
    assert traces["test_good"].status is SpanStatus.OK
    assert traces["test_bad"].status is SpanStatus.ERROR
    assert traces["test_known"].status is SpanStatus.OK
    assert {trace.model_count for trace in traces.values()} == {1}
    assert {trace.span_count for trace in traces.values()} == {3}
    assert len({trace.correlation.run_id for trace in traces.values()}) == 1

    spans = {span.name: span for span in reader.get_trace(traces["test_bad"].trace_id).spans}
    test, agent, call = spans["test_bad"], spans["support_agent"], spans["chat"]
    assert (test.is_root, agent.parent_span_id, call.parent_span_id) == (True, test.span_id, agent.span_id)
    assert test.error is not None
    assert test.error.kind == "AssertionError"
    assert "It arrives on Tuesday." in test.error.message
    assert test.metadata == {"test": "test_each_test_with_an_agent_is_one_run.py::test_bad"}
    assert test.duration_ns is not None and agent.duration_ns is not None
    assert test.duration_ns >= agent.duration_ns

    result.stdout.re_match_lines([
        r"=+ mcpd =+",
        r"4 runs, 4,400 tokens, \$0\.00\d+",
        r"FAILED .*::test_bad",
        rf"  {reader.endpoint}/app\?project={reader.project}&trace={test.trace_id}",
    ])


def test_scores_tags_and_output(pytester: pytest.Pytester, reader: Mcpd) -> None:
    pytester.makepyfile("""
        from agent import answer

        def test_answer(mcpd_run):
            reply = answer("Where is order 7?")
            mcpd_run.set_input("Where is order 7?")
            mcpd_run.set_output(reply)
            mcpd_run.tag("orders", "slow")
            mcpd_run.score("politeness", 0.5, reason="no greeting")
            assert mcpd_run.url.endswith(mcpd_run.trace_id)
    """)
    run(pytester).assert_outcomes(passed=1)
    [trace] = reader.list_traces().traces
    assert trace.tags == ["pytest", "orders", "slow"]
    detail = reader.get_trace(trace.trace_id, include=["scores"])
    assert detail.scores is not None
    [score] = detail.scores
    assert (score.scorer_id, score.value, score.reason) == ("politeness", 0.5, "no greeting")
    root = next(span for span in detail.spans if span.is_root)
    assert (root.input, root.output) == ("Where is order 7?", "It arrives on Friday.")


def test_without_mcpd_nothing_happens(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(agent=AGENT.replace("Mcpd()", "Mcpd(enabled=False)"))
    pytester.makepyfile("""
        from agent import answer
        from mcpd import Mcpd

        def test_answer(mcpd_run):
            assert answer("Where?") == "It arrives on Friday."
            mcpd_run.score("politeness", 1)
            assert mcpd_run.url == ""

        def test_the_sdk_is_untouched():
            assert Mcpd.trace.__module__ == "mcpd.client"
            assert not hasattr(Mcpd.trace, "__wrapped__")
    """)
    result = run(pytester)
    result.assert_outcomes(passed=2)
    result.stdout.no_fnmatch_line("*mcpd ==*")


def test_the_endpoint_can_stand_in_the_ini_file(pytester: pytest.Pytester, reader: Mcpd,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCPD_ENDPOINT")
    monkeypatch.delenv("MCPD_PROJECT")
    pytester.makeini(f"[pytest]\nmcpd_endpoint = {reader.endpoint}\nmcpd_project = {reader.project}\n")
    pytester.makepyfile("""
        from agent import answer

        def test_answer():
            assert answer("Where?")
    """)
    run(pytester).assert_outcomes(passed=1)
    assert [trace.name for trace in reader.list_traces().traces] == ["test_answer"]


def test_xdist(pytester: pytest.Pytester, reader: Mcpd) -> None:
    pytester.makepyfile("""
        import pytest
        from agent import answer

        @pytest.mark.parametrize("number", range(12))
        def test_answer(number):
            assert answer(f"Where is order {number}?") and number != 5
    """)
    result = run(pytester, "-n", "3")
    result.assert_outcomes(passed=11, failed=1)
    traces = reader.list_traces().traces
    assert {trace.name for trace in traces} == {f"test_answer[{number}]" for number in range(12)}
    assert len({trace.correlation.run_id for trace in traces}) == 1
    assert {trace.span_count for trace in traces} == {3}
    result.stdout.re_match_lines([r"12 runs, 13,200 tokens, .*", r"FAILED .*test_answer\[5\]", r"  http.*trace=.*"])


def test_asyncio(pytester: pytest.Pytester, reader: Mcpd) -> None:
    pytester.makepyfile("""
        import asyncio
        import pytest
        from agent import mcpd

        async def answer(question):
            async with mcpd.trace("support_agent"):
                await asyncio.sleep(0.01)
                async with mcpd.span("chat", kind="model_generation"):
                    await asyncio.sleep(0.01)

        @pytest.mark.asyncio
        async def test_one():
            await answer("a")

        @pytest.mark.asyncio
        async def test_two_agents():
            await asyncio.gather(answer("a"), answer("b"))
    """)
    run(pytester).assert_outcomes(passed=2)
    counts = {trace.name: trace.span_count for trace in reader.list_traces().traces}
    assert counts == {"test_one": 3, "test_two_agents": 5}


OTEL_AGENT = """
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    def set_up():
        provider = TracerProvider()
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(provider)

    def answer(question):
        with trace.get_tracer("agent").start_as_current_span("support_agent"):
            with trace.get_tracer("agent").start_as_current_span("chat") as call:
                call.set_attribute("gen_ai.operation.name", "chat")
                call.set_attribute("gen_ai.request.model", "gpt-4o-mini")
                call.set_attribute("gen_ai.usage.input_tokens", 1000)
                call.set_attribute("gen_ai.usage.output_tokens", 100)
        return "It arrives on Friday."
"""


@pytest.mark.parametrize("late", [False, True], ids=["set up at import", "set up in the test"])
def test_opentelemetry(pytester: pytest.Pytester, reader: Mcpd, monkeypatch: pytest.MonkeyPatch, late: bool) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", reader.endpoint)
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", f"mcpd.project={reader.project}")
    pytester.makepyfile(otel_agent=OTEL_AGENT)
    pytester.makepyfile(f"""
        import otel_agent
        if not {late}:
            otel_agent.set_up()

        def test_no_agent():
            pass

        def test_answer():
            if {late}:
                otel_agent.set_up()
            assert otel_agent.answer("Where?") == "Never."
    """)
    result = run(pytester)
    result.assert_outcomes(passed=1, failed=1)
    [trace] = reader.list_traces().traces
    assert (trace.name, trace.span_count, trace.status) == ("test_answer", 3, SpanStatus.ERROR)
    result.stdout.re_match_lines([r"1 run, 1,100 tokens, .*"])


def test_an_agent_with_a_project_of_its_own(pytester: pytest.Pytester, reader: Mcpd) -> None:
    pytester.makepyfile(agent=AGENT.replace("Mcpd()", f"Mcpd(project='{reader.project}-own')"))
    pytester.makepyfile("""
        from agent import answer

        def test_answer():
            assert answer("Where?")
    """)
    result = run(pytester)
    assert reader.list_traces().traces == []
    [trace] = reader.list_traces(project=f"{reader.project}-own").traces
    assert (trace.name, trace.span_count) == ("test_answer", 3)
    result.stdout.re_match_lines([r"1 run, 1,100 tokens, .*"])


def test_a_client_for_unit_tests_keeps_its_spans(pytester: pytest.Pytester, reader: Mcpd) -> None:
    pytester.makepyfile("""
        from mcpd.testing import TestClient

        def test_instrumentation():
            client = TestClient()
            with client.trace("support_agent"):
                with client.span("chat"):
                    pass
            [tree] = client.trees()
            assert tree.span.name == "support_agent"
            assert tree.span.parent_span_id is None
    """)
    run(pytester).assert_outcomes(passed=1)
    assert reader.list_traces().traces == []


def test_content_stays_here(pytester: pytest.Pytester, reader: Mcpd, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCPD_CAPTURE_PAYLOADS", "false")
    pytester.makepyfile("""
        from agent import answer

        def test_answer(mcpd_run):
            mcpd_run.set_input("my secret question")
            assert answer("my secret question") == "my secret answer"
    """)
    run(pytester).assert_outcomes(failed=1)
    [trace] = reader.list_traces().traces
    detail = reader.get_trace(trace.trace_id)
    assert "secret" not in repr(detail)
    root = next(span for span in detail.spans if span.is_root)
    assert root.error is not None and root.error.message == "AssertionError"


def test_a_daemon_that_is_down_changes_no_outcome(pytester: pytest.Pytester, reader: Mcpd,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCPD_ENDPOINT", f"http://127.0.0.1:{free_port()}")
    pytester.makepyfile("""
        from agent import answer

        def test_answer():
            assert answer("Where?")
    """)
    begin = time.monotonic()
    result = run(pytester)
    result.assert_outcomes(passed=1)
    assert result.ret == 0
    assert time.monotonic() - begin < 20
    result.stdout.fnmatch_lines(["mcpd could not be read: *"])


def test_a_wrong_key_changes_no_outcome(pytester: pytest.Pytester, reader: Mcpd, tmp_path_factory: pytest.TempPathFactory,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    process, endpoint = start_daemon(tmp_path_factory.mktemp("keys"), "--ingest-key", "right", "--read-key", "right")
    try:
        monkeypatch.setenv("MCPD_ENDPOINT", endpoint)
        monkeypatch.setenv("MCPD_API_KEY", "wrong")
        pytester.makepyfile("""
            from agent import answer

            def test_answer():
                assert answer("Where?")
        """)
        result = run(pytester)
        result.assert_outcomes(passed=1)
        result.stdout.fnmatch_lines(["mcpd could not be read: *401*"])
    finally:
        process.terminate()
        process.wait(10)
