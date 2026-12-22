from __future__ import annotations

import asyncio

from backend.api import sync


def test_sync_all_starts_background_task_on_event_loop(monkeypatch):
    calls = []

    def fake_start_background(*, max_pages=None):
        asyncio.get_running_loop()
        calls.append(max_pages)
        return True

    monkeypatch.setattr(sync.sync_service, "start_background", fake_start_background)

    response = asyncio.run(sync.sync_all(max_pages=4))

    assert response["status"] == "started"
    assert calls == [4]
