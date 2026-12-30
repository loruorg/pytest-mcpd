"""The hooks of pytest."""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator
from datetime import datetime, timezone
from typing import Any

import pytest
from mcpd import Mcpd, SpanStatus

from . import otel
from .dataset import ARGUMENT, MARKER, Dataset, read_dataset
from .experiment import PASSED, Plan, experiment_id
from .run import AgentRun, active_run, adopt_clients
from .summary import Results

#: How long the end of a session may wait for the last spans.
FLUSH_SECONDS = 5.0

RUN = pytest.StashKey[AgentRun]()
DATASET = pytest.StashKey[Dataset]()
PLUGIN = pytest.StashKey["Plugin"]()

SETTINGS = {
    "mcpd_endpoint": ("MCPD_ENDPOINT", "The address of mcpd, such as http://localhost:4317."),
    "mcpd_project": ("MCPD_PROJECT", "The mcpd project of the runs."),
}


def pytest_addoption(parser: pytest.Parser) -> None:
    for name, (variable, text) in SETTINGS.items():
        parser.addini(name, f"{text} The variable {variable} wins.", default="")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{MARKER}(source, scorers=()): run the test once for each case of a dataset, "
        f"from a .jsonl file or from mcpd, and record the session as an experiment.",
    )
    # The agent makes its own client from the same variables, so both send to one place.
    for name, (variable, _) in SETTINGS.items():
        value = config.getini(name)
        if value and not os.environ.get(variable):
            os.environ[variable] = value
    plugin = Plugin(config, Mcpd() if os.environ.get("MCPD_ENDPOINT") else None)
    config.stash[PLUGIN] = plugin
    config.pluginmanager.register(plugin, "mcpd-runs")


def pytest_unconfigure(config: pytest.Config) -> None:
    plugin = config.stash.get(PLUGIN, None)
    if plugin is not None:
        plugin.close()


@pytest.fixture
def mcpd_run(request: pytest.FixtureRequest) -> AgentRun:
    """The run that mcpd keeps of this test: score the answer, add tags, set the output."""
    run: AgentRun = request.node.stash[RUN]
    return run


class Plugin:
    """The state of one process: the main one, or a worker of pytest-xdist."""

    def __init__(self, config: pytest.Config, client: Mcpd | None) -> None:
        self.config = config
        self.client = client if client is not None and client.enabled else None
        worker: dict[str, Any] | None = getattr(config, "workerinput", None)
        self.is_worker = worker is not None
        self.session = worker["mcpd_session"] if worker else uuid.uuid4().hex
        self.results = Results(self.session, datetime.now(timezone.utc))
        self._clients: dict[int, Mcpd] = {}
        self._datasets: dict[tuple[str, str], Dataset] = {}
        self._restore = adopt_clients(self._see) if self.client is not None else None
        if self.client is not None:
            self._see(self.client)

    def _see(self, client: Mcpd) -> None:
        self._clients[id(client)] = client

    def close(self) -> None:
        if self._restore is not None:
            self._restore()
            self._restore = None

    @pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node: Any) -> None:
        """Give a worker of pytest-xdist the id of the session."""
        node.workerinput["mcpd_session"] = self.session

    # -- cases -----------------------------------------------------------------

    def pytest_generate_tests(self, metafunc: pytest.Metafunc) -> None:
        marker = metafunc.definition.get_closest_marker(MARKER)
        if marker is None:
            return
        if ARGUMENT not in metafunc.fixturenames:
            raise pytest.UsageError(
                f"{metafunc.definition.nodeid} has the marker {MARKER}, so it needs the argument {ARGUMENT}."
            )
        folder = metafunc.definition.path.parent
        key = (str(folder), repr(marker))
        if key not in self._datasets:
            self._datasets[key] = read_dataset(marker, folder, self.client)
        dataset = self._datasets[key]
        if dataset.cases is None:
            reason = f"mcpd is not configured, and the dataset {dataset.id} is there. Set MCPD_ENDPOINT."
            metafunc.parametrize(ARGUMENT, [pytest.param(None, marks=pytest.mark.skip(reason=reason))], ids=["skipped"])
            return
        metafunc.parametrize(ARGUMENT, dataset.cases, ids=[case.item_id for case in dataset.cases])
        metafunc.definition.stash[DATASET] = dataset

    def _plan(self, item: pytest.Item) -> Plan | None:
        marker = item.get_closest_marker(MARKER)
        if marker is None or not isinstance(item, pytest.Function):
            return None
        dataset = self._datasets.get((str(item.path.parent), repr(marker)))
        if dataset is None or dataset.cases is None:
            return None
        test = item.nodeid.partition("[")[0]
        return Plan(
            id=experiment_id(self.session, test),
            name=item.originalname,
            dataset=dataset.id,
            path=None if dataset.path is None else str(dataset.path),
            scorers=dataset.scorers,
            project="",
        )

    # -- one test ----------------------------------------------------------------

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item) -> None:
        run = AgentRun(item.name, item.nodeid, self.session, self.client)
        item.stash[RUN] = run
        plan = self._plan(item)
        if plan is not None:
            case = item.callspec.params[ARGUMENT]  # type: ignore[attr-defined]
            run.set_case(plan.id, case.item_id, case.input)

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_call(self, item: pytest.Item) -> Generator[None, Any, Any]:
        if self.client is None:
            return (yield)
        run = item.stash[RUN]
        run.begin()
        token = active_run.set(run)
        try:
            with otel.joined(run):
                return (yield)
        finally:
            active_run.reset(token)
            run.end()

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(
        self,
        item: pytest.Item,
        call: pytest.CallInfo[None],
    ) -> Generator[None, pytest.TestReport, pytest.TestReport]:
        report = yield
        run = item.stash.get(RUN, None)
        if call.when != "call" or self.client is None or run is None or not run.used:
            return report
        status, error = _outcome(report, call)
        plan = self._plan(item)
        if plan is not None and status is not SpanStatus.CANCELLED:
            run.score(PASSED, float(error is None), reason=None if error is None else error[0])
        written = run.write(status, error)
        if plan is not None:
            written["experiment"] = {**plan.dump(), "project": written["project"]}
        # A plain attribute of a report crosses from a worker of pytest-xdist to the main process.
        report.mcpd = written  # type: ignore[attr-defined]
        return report

    # -- the session -------------------------------------------------------------

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        written = getattr(report, "mcpd", None)
        if written is not None and not self.is_worker:
            self.results.add(report.nodeid, report.failed, written)

    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self) -> None:
        """Send what is left, here and not at the exit, because a worker of pytest-xdist does not get that far."""
        if self.client is None:
            return
        for client in self._clients.values():
            client.flush(FLUSH_SECONDS)
        otel.flush(FLUSH_SECONDS)

    def pytest_terminal_summary(self, terminalreporter: pytest.TerminalReporter) -> None:
        if self.client is not None and not self.is_worker:
            self.results.report(self.client, terminalreporter)


def _outcome(report: pytest.TestReport, call: pytest.CallInfo[None]) -> tuple[SpanStatus, tuple[str, str] | None]:
    """How the test ended, and for a failed one the kind and the text of its error."""
    if report.passed or hasattr(report, "wasxfail"):
        return SpanStatus.OK, None
    if report.skipped:
        return SpanStatus.CANCELLED, None
    if call.excinfo is None:
        return SpanStatus.ERROR, ("Failed", str(report.longrepr))
    crash = getattr(report.longrepr, "reprcrash", None)
    return SpanStatus.ERROR, (call.excinfo.typename, crash.message if crash is not None else str(call.excinfo.value))
