# -*- coding: utf-8 -*-
"""实测规则模式写操作闭环：提问 → 待确认 → 确认写入 → 复原。"""
import json
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:8000"


def call(method, path, payload=None, timeout=60):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data,
        headers={"Content-Type": "application/json"} if data else {},
        method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8")
            return r.status, (json.loads(body) if body else {})
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


# 找一条未读通知作为实验对象
st, d = call("GET", "/api/notices?unread_only=true&page_size=5")
items = d["items"]
target = items[0]
nid, title = target["id"], target["title"]
print(f"实验对象: #{nid} {title[:40]} (status={target['user_status']})")

st, d = call("GET", f"/api/notices/{nid}")
print("起始状态:", d["user_status"])

# 1) 提问
st, r = call("POST", "/api/assistant/chat", {
    "messages": [{"role": "user", "content": "把第 1 条标记为已读"}],
    "context": {"citations": [nid]},
})
print("\n[chat]", st, "mode=", r.get("mode"))
print("reply:", r.get("reply"))
pa = r.get("pending_action")
print("pending_action:", json.dumps(pa, ensure_ascii=False))

st, d = call("GET", f"/api/notices/{nid}")
print("确认前状态（应仍为 unread）:", d["user_status"])

# 2) 确认
if pa:
    st, a = call("POST", "/api/assistant/action", pa)
    print("\n[action]", st, json.dumps(a, ensure_ascii=False))

st, d = call("GET", f"/api/notices/{nid}")
print("确认后状态（应为 read）:", d["user_status"])

# 3) 复原
st, _ = call("PATCH", f"/api/notices/{nid}", {"status": "unread"})
st, d = call("GET", f"/api/notices/{nid}")
print("复原后状态（应为 unread）:", d["user_status"])

# 4) 「收藏的通知」仍是查询，不是写操作
st, r = call("POST", "/api/assistant/chat", {
    "messages": [{"role": "user", "content": "收藏的通知"}],
})
print("\n[收藏的通知]", st, "pending=", r.get("pending_action"),
      "| reply:", (r.get("reply") or "")[:60])

# 5) 寒暄
st, r = call("POST", "/api/assistant/chat", {
    "messages": [{"role": "user", "content": "你好"}],
})
print("\n[你好]", st, "| reply:", (r.get("reply") or "").splitlines()[0])

# 6) 超出范围的编号
st, r = call("POST", "/api/assistant/chat", {
    "messages": [{"role": "user", "content": "把第 9 条标记为已读"}],
    "context": {"citations": [nid]},
})
print("\n[第9条]", st, "| reply:", r.get("reply"))
