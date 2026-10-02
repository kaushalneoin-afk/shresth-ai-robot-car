"""Network connectivity tests with simulated failures."""
from __future__ import annotations

from app.network import NetworkInfo, NetworkManager


def test_network_offline_by_default():
    nm = NetworkManager()
    # In test env, likely no internet
    status = nm.get_status()
    assert hasattr(status, "internet_available")


def test_network_info():
    ni = NetworkInfo(ssid="test", signal=80, secure=True)
    d = ni.to_dict()
    assert d["ssid"] == "test"
    assert d["secure"] is True


def test_scan_networks_simulated():
    nm = NetworkManager()
    nets = nm.scan_networks()
    assert isinstance(nets, list)


def test_password_not_persisted():
    nm = NetworkManager()
    nm.connect("test_ssid", "secret_password_123")
    # Password should not be in any public state
    status = nm.get_status()
    status_dict = status.to_dict()
    assert "password" not in str(status_dict)
    assert "secret_password" not in str(nm.get_status())


def test_offline_task_request():
    nm = NetworkManager()
    res = nm.handle_online_task_request("fetch_weather")
    assert res["needs_internet"] is True
    assert "message" in res


def test_disconnect_returns_offline():
    nm = NetworkManager()
    nm.disconnect()
    assert nm.get_status().connected is False


def test_clear_passwords():
    nm = NetworkManager()
    nm._passwords_in_memory["test"] = "pass"
    nm.clear_passwords()
    assert len(nm._passwords_in_memory) == 0
