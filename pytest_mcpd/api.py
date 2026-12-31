"""The requests that the SDK has no method for."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from mcpd import Mcpd

__all__ = ["McpdUnavailable", "request"]

TIMEOUT_SECONDS = 15


class McpdUnavailable(Exception):
    """mcpd did not answer, or refused. The text says which and why."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def request(client: Mcpd, method: str, path: str, *, params: dict[str, str] | None = None, body: Any = None) -> Any:
    query = f"?{urllib.parse.urlencode(params)}" if params else ""
    headers = {"content-type": "application/json", "user-agent": "pytest-mcpd"}
    # A key of the hosted mcpd has one scope.
    key = client.scoped_keys.get("read" if method == "GET" else "write", client.api_key)
    if key:
        headers["authorization"] = f"Bearer {key}"
    call = urllib.request.Request(
        f"{client.endpoint}/v1/api/{path}{query}",
        method=method,
        headers=headers,
        data=None if body is None else json.dumps(body).encode(),
    )
    try:
        with urllib.request.urlopen(call, timeout=TIMEOUT_SECONDS) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        reason = error.read().decode(errors="replace")[:300]
        raise McpdUnavailable(f"{client.endpoint} answered {error.code} to {path}: {reason}", error.code) from error
    except (OSError, ValueError) as error:
        raise McpdUnavailable(f"{client.endpoint} did not answer: {error}") from error
