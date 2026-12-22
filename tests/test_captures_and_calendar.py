"""信息截取待分配池、自由合并、撤回、OCR 与日历任务测试。"""

from __future__ import annotations

import base64
import io
from datetime import date

from fastapi.testclient import TestClient

from backend.main import app
from backend.repository.calendar_repo import calendar_repo
from backend.repository.capture_repo import capture_repo
from backend.services.assistant import tools as tools_mod
from backend.services.capture_service import capture_service


class TestCaptureAndMergeWorkflow:
    def test_split_multi_tasks_and_retract_restore(self, temp_db):
        created = capture_service.ingest_text(
            "1. 明天18:00前提交实验报告到学习通\n2. 12月15日前报名挑战杯校赛",
            source_type="clipboard_text",
            source_label="剪贴板文本",
        )
        assert len(created) == 2
        assert capture_repo.count_pending() == 2

        # 截错了 → 撤回第一条
        retracted = capture_service.retract(created[0]["id"])
        assert retracted["status"] == "retracted"
        assert capture_repo.count_pending() == 1

        # 误撤回 → 恢复
        restored = capture_service.restore(created[0]["id"])
        assert restored["status"] == "pending"
        assert capture_repo.count_pending() == 2

        # 快捷撤回最近一条（对应全局热键 Ctrl+Alt+X）
        latest = capture_service.retract_latest_pending()
        assert latest is not None
        assert capture_repo.count_pending() == 1
        capture_service.restore(latest["id"])
        assert capture_repo.count_pending() == 2

    def test_merge_two_tasks_by_user_preference(self, temp_db):
        t1 = capture_service.ingest_text(
            "明天下午交系统设计实验报告",
            source_label="剪贴板文本",
            skip_dedup=True,
        )[0]
        t2 = capture_service.ingest_text(
            "提交命名格式：学号+姓名，打包发送给课代表，12月18日截止",
            source_label="截图 OCR",
            skip_dedup=True,
        )[0]

        merged = capture_service.merge_tasks(
            [t1["id"], t2["id"]],
            title="系统设计实验报告（含命名要求）",
            content=f"{t1['content']}\n补充要求：{t2['content']}",
            deadline="2026-12-18",
            due_time="18:00",
            category="教务",
        )
        assert merged["status"] == "pending"
        assert merged["source_type"] == "merged"
        assert merged["merged_from"] == [t1["id"], t2["id"]]
        assert merged["deadline"] == "2026-12-18"
        assert merged["due_time"] == "18:00"
        assert capture_repo.get(t1["id"])["status"] == "merged"
        assert capture_repo.get(t2["id"])["status"] == "merged"
        assert capture_repo.count_pending() == 1

    def test_assign_to_calendar_and_inbox(self, temp_db):
        item = capture_service.ingest_text(
            "周五前交毕业论文选题表",
            skip_dedup=True,
        )[0]
        res = capture_service.assign(
            item["id"],
            task_date="2026-12-11",
            title="提交毕业论文选题表",
            due_time="17:00",
            category="教务",
            priority="high",
            also_add_to_inbox=True,
        )
        assert res["calendar_task"]["task_date"] == "2026-12-11"
        assert res["calendar_task"]["priority"] == "high"
        assert res["notice_id"] is not None
        assert capture_repo.get(item["id"])["status"] == "assigned"

        day_tasks = calendar_repo.list_by_date("2026-12-11")
        assert len(day_tasks) == 1
        assert day_tasks[0]["title"] == "提交毕业论文选题表"


class TestCapturesAndCalendarAPI:
    def test_api_end_to_end_and_image_upload(self, seeded_db, tmp_path, monkeypatch):
        from backend.config import settings

        monkeypatch.setattr(settings, "captures_dir", tmp_path / "captures")

        client = TestClient(app)
        if True:
            # 1) 开关控制
            r = client.post("/api/captures/watcher", json={"enabled": True})
            assert r.status_code == 200
            assert r.json()["enabled"] is True

            # 2) 上传一张纯白测试 PNG（测试离线 OCR 容错 + 原图保存与访问）
            from PIL import Image

            img = Image.new("RGB", (120, 40), color=(255, 255, 255))
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")

            r_img = client.post("/api/captures/image", json={"image_base64": b64})
            assert r_img.status_code == 200
            img_item = r_img.json()["items"][0]
            assert len(img_item["image_paths"]) == 1

            r_media = client.get(f"/api/captures/media/{img_item['image_paths'][0]}")
            assert r_media.status_code == 200
            assert r_media.headers["content-type"].startswith("image/png")

            # 3) 再截取一条文本，和上面那条拼成一个任务
            r_txt = client.post(
                "/api/captures/text",
                json={"raw_text": "下周三前交操作系统作业"},
            )
            assert r_txt.status_code == 200
            txt_item = r_txt.json()["items"][0]

            r_merge = client.post(
                "/api/captures/merge",
                json={
                    "task_ids": [img_item["id"], txt_item["id"]],
                    "title": "操作系统作业（含截图要求）",
                    "deadline": "2026-12-16",
                    "category": "教务",
                },
            )
            assert r_merge.status_code == 200
            merged_id = r_merge.json()["item"]["id"]
            assert len(r_merge.json()["item"]["image_paths"]) == 1

            # 4) 分配到日历
            r_assign = client.post(
                f"/api/captures/{merged_id}/assign",
                json={"task_date": "2026-12-16", "due_time": "20:00"},
            )
            assert r_assign.status_code == 200

            # 5) 日历上直接手动再写一条任务，并勾选完成
            r_cal = client.post(
                "/api/calendar/tasks",
                json={
                    "title": "复习编译原理",
                    "task_date": "2026-12-16",
                    "category": "个人",
                    "priority": "high",
                },
            )
            assert r_cal.status_code == 201
            cal_id = r_cal.json()["task"]["id"]

            r_patch = client.patch(f"/api/calendar/tasks/{cal_id}", json={"status": "done"})
            assert r_patch.status_code == 200
            assert r_patch.json()["task"]["status"] == "done"

            r_view = client.get("/api/calendar", params={"month": "2026-12"})
            assert r_view.status_code == 200
            titles = {t["title"] for t in r_view.json()["tasks"]}
            assert {"操作系统作业（含截图要求）", "复习编译原理"} <= titles

            # 6) 小通只读工具能查到日历任务
            tool_res = tools_mod.execute(
                "get_calendar_tasks",
                {"start_date": "2026-12-16", "end_date": "2026-12-16"},
            )
            assert tool_res.ok is True
            assert len(tool_res.data["tasks"]) == 2

            # 7) 测试真实文字渲染截图 OCR + /reocr 重新识别
            from PIL import ImageDraw, ImageFont

            txt_img = Image.new("RGB", (560, 120), color=(255, 255, 255))
            draw = ImageDraw.Draw(txt_img)
            try:
                font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 28)
            except OSError:
                font = ImageFont.load_default()
            draw.text((24, 36), "Deadline 2026-12-20 Submit Report", fill=(0, 0, 0), font=font)
            buf2 = io.BytesIO()
            txt_img.save(buf2, format="PNG")
            b64_txt = base64.b64encode(buf2.getvalue()).decode("ascii")

            r_ocr = client.post("/api/captures/image", json={"image_base64": b64_txt})
            assert r_ocr.status_code == 200
            ocr_item = r_ocr.json()["items"][0]
            assert "Submit" in ocr_item["content"] or "Deadline" in ocr_item["content"]

            r_reocr = client.post(f"/api/captures/{ocr_item['id']}/reocr")
            assert r_reocr.status_code == 200
            assert "Submit" in r_reocr.json()["item"]["content"] or "Deadline" in r_reocr.json()["item"]["content"]

            # 8) 测试新增的日程提醒、.ics 导出、AI/规则精炼及 .db 备份与无损合并导入
            from datetime import timedelta

            today_str = date.today().isoformat()
            tomorrow_str = (date.today() + timedelta(days=1)).isoformat()
            r_due = client.post(
                "/api/calendar/tasks",
                json={"title": "明日材料提交", "task_date": tomorrow_str, "due_time": "17:00"},
            )
            assert r_due.status_code == 201

            r_rem = client.get("/api/calendar/reminders", params={"days": 2})
            assert r_rem.status_code == 200
            rem_titles = {it["title"] for it in r_rem.json()["items"]}
            assert "明日材料提交" in rem_titles

            from backend.services.reminder_service import reminder_service

            sent_alerts: list[tuple[str, str]] = []
            reminder_service.attach_notifier(lambda t, m: sent_alerts.append((t, m)))
            first_notify = reminder_service.check_and_notify(days_ahead=2)
            assert first_notify["notified"] >= 1
            assert len(sent_alerts) == 1
            # 同一阶段二次检测应去重，不再重复弹窗
            second_notify = reminder_service.check_and_notify(days_ahead=2)
            assert second_notify["notified"] == 0
            reminder_service.attach_notifier(None)

            r_ics = client.get("/api/calendar/export.ics")
            assert r_ics.status_code == 200
            assert "BEGIN:VCALENDAR" in r_ics.text
            assert "明日材料提交" in r_ics.text

            r_ref = client.post(f"/api/captures/{ocr_item['id']}/refine")
            assert r_ref.status_code == 200
            assert r_ref.json()["item"]["title"]

            r_bak = client.get("/api/settings/backup.db")
            assert r_bak.status_code == 200
            assert r_bak.content[:16] == b"SQLite format 3\x00"

            b64_db = base64.b64encode(r_bak.content).decode("ascii")
            r_imp = client.post(
                "/api/settings/import-db",
                json={"db_base64": b64_db, "mode": "merge"},
            )
            assert r_imp.status_code == 200
            assert r_imp.json()["mode"] == "merge"

            # 9) 关闭截取模式
            r_off = client.post("/api/captures/watcher", json={"enabled": False})
            assert r_off.status_code == 200
            assert r_off.json()["enabled"] is False
            _ = today_str
