"""An active receipt must identify this approved delivery and release."""

import pytest
from agentworks.intake import matching_receipt


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"release": "other"}, id="wrong-pin"),
        pytest.param({"run": "other"}, id="wrong-run"),
        pytest.param({"delivery_enabled": False}, id="no-approval"),
        pytest.param({"stage": ""}, id="empty-stage"),
        pytest.param({"stage": "queued"}, id="inconsistent-stage"),
    ],
)
def test_conflicting_delivery_receipt(change: dict[str, object]) -> None:
    active = dict(
        run="selected", release="pin", delivery_enabled=True, stage="validate", status="running"
    )
    assert matching_receipt(active, "selected", "pin", True)
    assert not matching_receipt(active | change, "selected", "pin", True)
