from __future__ import annotations

import pytest

from pytest_mcpd.summary import _money


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0, "$0.00"),
        (0.000095, "$0.000095"),
        (0.00084, "$0.00084"),
        (0.0831, "$0.083"),
        (0.5, "$0.50"),
        (12.5, "$12.50"),
    ],
)
def test_money(value: float, text: str) -> None:
    assert _money(value) == text
