# pytest-mcpd

- `plugin.py` has the hooks, `run.py` is one test as one run, `otel.py` joins the spans of OpenTelemetry, `dataset.py` reads
  cases, `experiment.py` turns a session into an experiment, and `summary.py` prints the end.
- A test is written only when an agent recorded something in it, at its end, with `Mcpd.record`. Until then only its ids
  exist.
- While mcpd is configured, `adopt_clients` replaces `Mcpd.trace` and `Mcpd.span`, because `trace` opens a new run on
  purpose. It uses only the public arguments `parent` and `traceparent`. `pytest_unconfigure` puts both back.
- What the main process needs of a run crosses from a worker of pytest-xdist as plain values in `report.mcpd`. The main
  process creates the experiments, after all workers have sent their spans.
- Nothing may change the outcome of a test or of the session. An error of mcpd is one line in the summary.
- Each rule has a test in `tests` that runs pytest in a process of its own against a real mcpd.
- The SDK is `mcpd-sdk` from PyPI. Add here only what pytest needs. A request without a method in the SDK goes in `api.py`.
