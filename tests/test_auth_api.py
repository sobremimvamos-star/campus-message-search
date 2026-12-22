from __future__ import annotations

import asyncio

from backend.api import auth


def test_start_login_schedules_login_on_running_event_loop(monkeypatch):
    started = asyncio.Event()

    async def fake_run_login(timeout):
        started.set()

    monkeypatch.setattr(auth, "_run_login", fake_run_login)
    monkeypatch.setattr(auth.login_tracker, "active", False)

    async def exercise():
        response = await auth.start_login(timeout=30)
        await asyncio.wait_for(started.wait(), timeout=1)
        return response

    response = asyncio.run(exercise())

    assert response["status"] == "started"
    assert response["login"]["phase"] == "idle"
