"""浏览器内人工标注接口。"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..ai.schema import ALLOWED_CATEGORIES
from ..config import settings

router = APIRouter(prefix="/api/eval", tags=["评估标注"])
LABEL_PATH = settings.project_root / "eval" / "labels" / "gold_v2.jsonl"
_LOCK = threading.Lock()


class LabelUpdate(BaseModel):
    gold_category: str = Field(min_length=1)
    labeled_by: str = Field(default="human", min_length=1, max_length=80)
    reviewed: bool = True
    note: str = Field(default="", max_length=1000)


def _load_records() -> list[dict[str, Any]]:
    if not LABEL_PATH.exists():
        raise HTTPException(status_code=404, detail=f"找不到标注文件：{LABEL_PATH}")
    records: list[dict[str, Any]] = []
    try:
        for line_no, line in enumerate(LABEL_PATH.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip():
                records.append(json.loads(line))
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=500, detail=f"读取标注文件失败：{exc}") from exc
    return records


def _public_record(rec: dict[str, Any], index: int) -> dict[str, Any]:
    """只返回人工标注所需数据，排除系统预测字段。"""
    return {
        "index": index,
        "id": str(rec.get("id", "")),
        "title": rec.get("title", ""),
        "department": rec.get("department", ""),
        "site_category": rec.get("site_category", ""),
        "publish_date": rec.get("publish_date"),
        "url": rec.get("url", ""),
        "gold_category": rec.get("gold_category") or "",
        "labeled_by": rec.get("labeled_by") or "",
        "reviewed": bool(rec.get("reviewed")),
        "note": rec.get("note") or "",
    }


def _stats(records: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "total": len(records),
        "labeled": sum(bool(r.get("gold_category")) for r in records),
        "reviewed": sum(bool(r.get("reviewed")) for r in records),
        "remaining": sum(not bool(r.get("gold_category")) for r in records),
    }


def _save_records(records: list[dict[str, Any]]) -> None:
    LABEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp_path = LABEL_PATH.with_suffix(".jsonl.tmp")
    payload = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
    try:
        temp_path.write_text(payload, encoding="utf-8", newline="\n")
        os.replace(temp_path, LABEL_PATH)
    except OSError as exc:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise HTTPException(status_code=500, detail=f"保存标注失败：{exc}") from exc


@router.get("/labels", summary="读取人工标注候选")
def get_labels() -> dict[str, Any]:
    with _LOCK:
        records = _load_records()
    return {
        "items": [_public_record(r, i) for i, r in enumerate(records)],
        "categories": ALLOWED_CATEGORIES,
        "stats": _stats(records),
        "file": str(LABEL_PATH),
    }


@router.put("/labels/{index}", summary="保存一条人工标注")
def update_label(index: int, body: LabelUpdate) -> dict[str, Any]:
    if body.gold_category not in ALLOWED_CATEGORIES:
        raise HTTPException(
            status_code=422,
            detail=f"类别必须是：{'、'.join(ALLOWED_CATEGORIES)}",
        )
    with _LOCK:
        records = _load_records()
        if index < 0 or index >= len(records):
            raise HTTPException(status_code=404, detail="标注条目不存在")
        rec = records[index]
        rec["gold_category"] = body.gold_category
        rec["labeled_by"] = body.labeled_by
        rec["reviewed"] = body.reviewed
        rec["note"] = body.note
        _save_records(records)
        item = _public_record(rec, index)
        stats = _stats(records)
    return {"item": item, "stats": stats}
