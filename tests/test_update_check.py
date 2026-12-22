"""GitHub Releases 轻量更新检查服务与设置接口测试。"""

from __future__ import annotations

import io
import json
import urllib.error

from fastapi.testclient import TestClient

from backend.main import app
from backend.repository.settings_repo import settings_repo
from backend.services import update_service


class _FakeResp:
    def __init__(self, payload: dict) -> None:
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_normalize_repo_and_version_compare():
    assert update_service.normalize_repo("alice/campus-app") == "alice/campus-app"
    assert (
        update_service.normalize_repo("https://github.com/alice/campus-app/")
        == "alice/campus-app"
    )
    assert (
        update_service.normalize_repo("https://github.com/alice/campus-app.git")
        == "alice/campus-app"
    )
    assert update_service.normalize_repo("invalid repo!") == ""

    assert update_service.is_newer_version("v0.3.1", "0.3.0") is True
    assert update_service.is_newer_version("1.0.0", "0.9.9") is True
    assert update_service.is_newer_version("v0.3.0", "0.3.0") is False
    assert update_service.is_newer_version("0.3.0-beta.1", "0.3.0") is False
    assert update_service.is_newer_version("0.2.9", "0.3.0") is False


def test_check_update_unconfigured_and_auto_disabled(temp_db, monkeypatch):
    update_service.reset_cache()
    monkeypatch.setattr(update_service.settings, "github_repo", "")
    res = update_service.check_github_release()
    assert res["status"] == "unconfigured"
    assert res["has_update"] is False

    settings_repo.set("update_check_enabled", "0")
    res_off = update_service.check_github_release(auto=True)
    assert res_off["status"] == "disabled"
    assert res_off["has_update"] is False


def test_check_update_api_newer_and_404(temp_db, monkeypatch):
    update_service.reset_cache()

    def _fake_urlopen(req, timeout=4.0):
        assert "repos/alice/campus-notice/releases/latest" in req.full_url
        return _FakeResp(
            {
                "tag_name": "v9.9.9",
                "name": "Stage 3 Final",
                "html_url": "https://github.com/alice/campus-notice/releases/tag/v9.9.9",
                "published_at": "2026-12-16T10:00:00Z",
                "body": "新增跨机微信直连与批量提纯",
                "assets": [
                    {
                        "name": "campus-setup.exe",
                        "browser_download_url": "https://github.com/alice/campus-notice/releases/download/v9.9.9/campus-setup.exe",
                    }
                ],
            }
        )

    monkeypatch.setattr(update_service.urllib.request, "urlopen", _fake_urlopen)

    with TestClient(app) as client:
        put_res = client.put(
            "/api/settings",
            json={"update_repo": "https://github.com/alice/campus-notice", "update_check_enabled": True},
        )
        assert put_res.status_code == 200

        chk = client.get("/api/settings/update-check?force=true")
        assert chk.status_code == 200
        body = chk.json()
        assert body["status"] == "ok"
        assert body["has_update"] is True
        assert body["latest_version"] == "9.9.9"
        assert body["asset_url"].endswith("campus-setup.exe")

        health = client.get("/api/health").json()
        assert health["version"] == update_service.APP_VERSION

    # 模拟仓库尚无 Release (404)
    update_service.reset_cache()

    def _fake_404(req, timeout=4.0):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(update_service.urllib.request, "urlopen", _fake_404)
    res_404 = update_service.check_github_release("alice/empty-repo", force=True)
    assert res_404["status"] == "error"
    assert res_404["has_update"] is False
    assert "Release" in res_404["message"]
