"""Header switch for the Mac's Low Power Mode."""

import pytest
from fastapi.testclient import TestClient

from mam.helpers import power_mode
from mam.manager.app import create_app


@pytest.fixture
def client(settings):
    with TestClient(create_app(start_queue=False)) as c:
        yield c


def test_parses_pmset_output():
    assert power_mode.parse_low_power(" sleep 1\n lowpowermode         1\n") is True
    assert power_mode.parse_low_power(" lowpowermode 0\n") is False
    assert power_mode.parse_low_power(" sleep 1\n") is None


def test_header_is_empty_when_not_supported(client, monkeypatch):
    monkeypatch.setattr(power_mode, "low_power_mode", lambda: None)
    assert client.get("/nav/power").text == ""


def test_header_shows_state_and_switches(client, monkeypatch):
    state = {"low": True}
    monkeypatch.setattr(power_mode, "low_power_mode", lambda: state["low"])
    monkeypatch.setattr(power_mode, "set_low_power_mode", lambda on: state.update(low=on))
    assert "fa-battery-quarter" in client.get("/nav/power").text
    resp = client.post("/nav/power", data={"low": "0"})
    assert state["low"] is False and "fa-bolt" in resp.text


def test_refused_change_shows_the_reason(client, monkeypatch):
    def refuse(on):
        raise power_mode.PowerModeError("Power mode not changed (cancelled)")

    monkeypatch.setattr(power_mode, "low_power_mode", lambda: True)
    monkeypatch.setattr(power_mode, "set_low_power_mode", refuse)
    resp = client.post("/nav/power", data={"low": "0"})
    assert "cancelled" in resp.text and "fa-triangle-exclamation" in resp.text
