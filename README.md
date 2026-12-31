# pytest-mcpd

A pytest plugin that records each test of an AI agent as a run in [mcpd](https://mcpd.sh), with the test's outcome and every
model call and tool call the agent made in it. When a test fails, pytest prints the link to its run.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="store/run-dark.png" />
  <img alt="A failed test in mcpd: the test, the agent, its two model calls and the tool call that failed on a timeline, with the assertion beside them" src="store/run-light.png" />
</picture>

mcpd is open source and records what AI agents do. You run it yourself as one binary, or use the hosted version.

## Install

```sh
pip install git+https://github.com/loruorg/pytest-mcpd
```

Start mcpd and name its address. Without `MCPD_ENDPOINT`, the plugin does nothing.

```sh
docker run -d -p 127.0.0.1:4317:4317 -v mcpd-data:/data ghcr.io/loruorg/mcpd
export MCPD_ENDPOINT=http://localhost:4317
pytest
```

You change no test. An agent that uses the [mcpd SDK](https://mcpd.sh/docs/sdks/python) or OpenTelemetry records its spans as
before, and the plugin puts them under the test. A test without an agent leaves nothing in mcpd.

```
===================================== mcpd =====================================
4 runs, 4,400 tokens, $0.00084
FAILED tests/test_agent.py::test_refund
  http://localhost:4317/app?project=default&trace=1c27535996cd9002cc43cf2fa3a5581f
```

For OpenTelemetry, set the exporter to the same mcpd: `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317`.

## Score an answer

The fixture `mcpd_run` is the run of the test:

```python
def test_refund(mcpd_run):
    reply = agent.answer("I want my money back for order 7.")
    mcpd_run.score("politeness", rate(reply))  # on a scale of 0 to 1, or give min and max
    mcpd_run.tag("refunds")
    assert "passed on" in reply
```

It also has `set_input`, `set_output`, `url`, `trace_id`, and `traceparent`, the header that makes an agent in another
process a part of the run. Without mcpd, the fixture is there and sends nothing.

## Test with a dataset

A dataset is a file with one case on each line:

```json
{"item_id": "order-late", "input": "Where is order 4417?", "expected": "It arrives on 3 March."}
{"item_id": "order-unknown", "input": "Where is order 9999?", "expected": "There is no order 9999."}
```

Each case becomes a test with the argument `case`:

```python
import pytest


@pytest.mark.mcpd_dataset("questions.jsonl", scorers=["exact_match"])
def test_questions(case, mcpd_run):
    reply = agent.answer(case.input)
    mcpd_run.set_output(reply)
    assert reply == case.expected
```

The session is recorded as an [experiment](https://mcpd.sh/docs/experiments). mcpd runs the
[scorers](https://mcpd.sh/docs/testing) on the outputs, and the plugin compares each score with the session before:

```
Experiment test_questions on questions, 20 cases
  exact_match  0.400, was 1.000: regressed
  test_passed  0.400, was 1.000: regressed
```

`test_passed` is the share of the cases whose test passed. mcpd calls a change a regression from 20 cases on each side, and
only when the 95% confidence interval lies on the worse side. A regression does not fail the session by itself.

For a dataset that is in mcpd already, give its id in place of the file: `@pytest.mark.mcpd_dataset("support-questions")`.

## In GitHub Actions

The [mcpd action](https://github.com/loruorg/mcpd-action) starts mcpd in the job and sets `MCPD_ENDPOINT`, so this is all:

```yaml
- uses: actions/checkout@v6
- uses: loruorg/mcpd-action@v1
- run: pip install -r requirements.txt
- run: pytest tests/agent
```

The job summary then lists the tests with their cost, and a pull request is compared with its base branch.

## Settings

| Variable                | `pytest.ini`    |                                                                                                |
| ----------------------- | --------------- | ---------------------------------------------------------------------------------------------- |
| `MCPD_ENDPOINT`         | `mcpd_endpoint` | The address of mcpd. `https://api.mcpd.sh` for the hosted one                                  |
| `MCPD_API_KEY`          |                 | A key with the ingest scope. The tests send their runs with it                                 |
| `MCPD_READ_KEY`         |                 | A key with the read scope, for tokens, cost and experiments, when the first one has not got it |
| `MCPD_WRITE_KEY`        |                 | A key with the write scope, for experiments, when the first one has not got it                 |
| `MCPD_PROJECT`          | `mcpd_project`  | The project of the runs, `default` without it. For the hosted mcpd, the project of the key     |
| `MCPD_CAPTURE_PAYLOADS` |                 | `false` leaves prompts, answers and the text of failed assertions out                          |

The hosted mcpd gives each key one scope. Its ingest key alone gives you the runs, the scores and the links of the failed
tests. With the read key you also get the totals, and with the write key the experiments. On an mcpd of your own, one key can
have all three scopes.

`pytest -p no:mcpd` runs a session without the plugin.

## What it records

- One run for each test in which an agent recorded something, with the name of the test, its start and end, and the tag
  `pytest`. All runs of a session have the same run id.
- The outcome. A failed test is an error with the text of the assertion, a skipped one is cancelled, and an expected failure
  (`xfail`) is a success.
- Under it the spans of the agent, from the mcpd SDK and from OpenTelemetry.
- Only what happens while the test itself runs. An agent that runs in a fixture leaves a run of its own.

It works with pytest-xdist, where all workers belong to one session, and with pytest-asyncio.

The plugin sends its data to the address that you set and nowhere else, and it has no telemetry. When mcpd is down or refuses
the key, the outcome of the tests stays the same, and the end of the session says what happened.

## Develop

You need [uv](https://docs.astral.sh/uv/) and the `mcpd` binary on the `PATH`.

```sh
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest -n 4
```

The tests start an mcpd of their own and run pytest in it as a user does.

The [integration page](https://mcpd.sh/integrations/pytest) has more examples. Questions go to the
[issues](https://github.com/loruorg/pytest-mcpd/issues) or to hi@mcpd.sh.

## Star History

<a href="https://gitdebt.com/loruorg/pytest-mcpd?ref=readme">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.gitdebt.com/api/repos/loruorg/pytest-mcpd/chart.svg?theme=dark&animate=1" />
    <img alt="Cumulative GitHub stars for loruorg/pytest-mcpd over time" src="https://api.gitdebt.com/api/repos/loruorg/pytest-mcpd/chart.svg?theme=light&animate=1" />
  </picture>
</a>

## Contributors

<a href="https://gitdebt.com/loruorg/pytest-mcpd?ref=readme">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.gitdebt.com/api/repos/loruorg/pytest-mcpd/stats/contributors.svg?theme=dark&animate=1" />
    <img alt="Everyone who has landed commits in loruorg/pytest-mcpd, ranked by commit count" src="https://api.gitdebt.com/api/repos/loruorg/pytest-mcpd/stats/contributors.svg?theme=light&animate=1" />
  </picture>
</a>

## License

[Apache-2.0](LICENSE)
