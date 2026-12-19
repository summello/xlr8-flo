"""Shrink one throttle window and drive its clock."""


def controlled(monkeypatch, window, limit):
    now = [1000.0]
    monkeypatch.setattr(window, "clock", lambda: now[0])
    monkeypatch.setattr(window, "limit", limit)
    monkeypatch.setattr(window, "windows", {})
    return now


def assert_refused(response):
    assert response.status_code == 429, response.text
    assert response.json()["type"].endswith("/too-many-requests"), response.text
    assert response.headers["retry-after"] == "60"
