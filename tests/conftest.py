from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
import urllib.request
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from mcpd import Mcpd

pytest_plugins = ["pytester"]

AGENT = '''
from mcpd import Mcpd, SpanKind

mcpd = Mcpd()


def answer(question, reply="It arrives on Friday."):
    """An agent that opens a run of its own, as in production."""
    with mcpd.trace("support_agent") as run:
        run.set_input(question)
        with mcpd.span("chat", kind=SpanKind.MODEL_GENERATION) as call:
            call.set_model("gpt-4o-mini", provider="openai")
            call.set_output(reply)
            call.set_usage(input_tokens=1000, output_tokens=100)
        run.set_output(reply)
        return reply
'''


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def start_daemon(folder: Path, *arguments: str) -> tuple[subprocess.Popen[bytes], str]:
    binary = shutil.which("mcpd")
    if binary is None:
        if os.environ.get("MCPD_REQUIRE_LIVE"):
            pytest.fail("mcpd is not on the PATH, and MCPD_REQUIRE_LIVE is set.")
        pytest.skip("mcpd is not on the PATH: curl -fsSL https://mcpd.sh/install.sh | sh")
    endpoint = f"http://127.0.0.1:{free_port()}"
    env = {name: value for name, value in os.environ.items() if not name.startswith("MCPD_")}
    process = subprocess.Popen(
        [binary, "serve", "--listen", endpoint.removeprefix("http://"), "--data", str(folder / "mcpd.db"), *arguments],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(300):
        try:
            urllib.request.urlopen(f"{endpoint}/readyz", timeout=1).close()
            return process, endpoint
        except OSError:
            time.sleep(0.1)
    process.kill()
    raise RuntimeError("mcpd did not start")


@pytest.fixture(scope="session")
def daemon(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    process, endpoint = start_daemon(tmp_path_factory.mktemp("mcpd"))
    yield endpoint
    process.terminate()
    process.wait(10)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith(("MCPD_", "OTEL_")):
            monkeypatch.delenv(name)


@pytest.fixture
def reader(daemon: str, monkeypatch: pytest.MonkeyPatch, pytester: pytest.Pytester) -> Mcpd:
    """A project of its own in the daemon, set up for the inner session, and a client that reads it back."""
    project = f"p-{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv("MCPD_ENDPOINT", daemon)
    monkeypatch.setenv("MCPD_PROJECT", project)
    pytester.makepyfile(agent=AGENT)
    return Mcpd(daemon, project=project)
