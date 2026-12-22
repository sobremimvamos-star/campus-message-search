"""pytest 公共配置。

关键作用：把数据库指向临时文件，避免测试污染开发数据。

之所以需要显式处理：database 模块用 thread-local 缓存连接，
且路径取自全局 settings。这里在每次测试前替换 settings.db_path，
database.get_connection() 会检测到路径变化并自动重连。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# 让测试能 import backend（与 run_backend.py 同样的理由：
# 本机 Python 处于 safe_path 模式，不会自动加入项目根目录）
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import settings  # noqa: E402
from backend.db import database  # noqa: E402


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    """把数据库切到一个临时文件，测试结束后自动还原。"""
    original = settings.db_path
    db_file = tmp_path / "test.db"

    monkeypatch.setattr(settings, "db_path", db_file)
    database.close_connection()
    database.init_db()

    yield db_file

    database.close_connection()
    monkeypatch.setattr(settings, "db_path", original)
    database.close_connection()


@pytest.fixture
def seeded_db(temp_db):
    """在临时库里灌入真实抓取的 20 条通知。"""
    import json

    from backend.collector.types import RawNotice
    from backend.repository.notice_repo import notice_repo

    fixtures = Path(__file__).parent / "fixtures"
    expected = json.loads((fixtures / "expected.json").read_text(encoding="utf-8"))

    base = "https://nbw.sztu.edu.cn/"
    notices = [
        RawNotice(
            title=e["title"],
            url=base + e["url"],
            site_category=e["category"],
            department=e["department"],
            publish_date=__import__("datetime").date.fromisoformat(e["date"]),
            has_attachment=e["has_attachment"],
        )
        for e in expected
    ]
    notice_repo.insert_many(source_id=1, notices=notices)
    return temp_db
