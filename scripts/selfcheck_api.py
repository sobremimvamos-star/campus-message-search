# -*- coding: utf-8 -*-
"""端到端功能自检脚本（只读 + 安全写操作）。"""
import json
import urllib.parse
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:8000"


def call(method, path, payload=None, timeout=90):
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


def ask(msg, context=None):
    body = {"messages": [{"role": "user", "content": msg}]}
    if context:
        body["context"] = context
    return call("POST", "/api/assistant/chat", body)


print("=" * 70)
print("1) 小通助手 —— 规则模式问答")
print("=" * 70)
for q in ["奖学金有哪些", "未读的通知", "这周要交什么", "考试安排", "你好"]:
    st, d = ask(q)
    if st != 200:
        print(f"  [{st}] {q} -> {str(d)[:200]}")
        continue
    print(f"  [{st}] Q: {q}")
    print(f"       mode={d.get('mode')} intent={d.get('intent')} tool={d.get('tool')}")
    print(f"       reply: {(d.get('reply') or '')[:300]}")
    print(f"       citations: {len(d.get('citations') or [])}")

print()
print("=" * 70)
print("2) 助手 —— 写操作必须先确认（pending_action）")
print("=" * 70)
for q in ["把第 1 条标记为已读", "把第 1 条设为活动"]:
    st, d = ask(q)
    if isinstance(d, dict):
        print(f"  [{st}] Q: {q}")
        print(f"       reply: {(d.get('reply') or '')[:200]}")
        print(f"       pending_action: {json.dumps(d.get('pending_action'), ensure_ascii=False)[:300]}")
    else:
        print(f"  [{st}] {str(d)[:300]}")

print()
print("=" * 70)
print("3) 通知列表 / 搜索 / 详情")
print("=" * 70)
for qs in ["search=奖学金", "unread_only=true", "deadline_within=7", "category=教务", "starred_only=true"]:
    st, d = call("GET", "/api/notices?limit=5&" + qs.replace("奖学金", urllib.parse.quote("奖学金")).replace("教务", urllib.parse.quote("教务")))
    print(f"  {qs}: [{st}] total={d.get('total')} items={len(d.get('items') or []) if isinstance(d,dict) else d}")
st, one = call("GET", "/api/notices/85")
print(f"  detail id=85: [{st}] title={(one.get('title') if isinstance(one,dict) else '')[:40]}")

print()
print("=" * 70)
print("4) 粘贴导入（真实博达 HTML 片段）")
print("=" * 70)
html = '''<ul class="news-ul">
<li><span class="news_title"><a href="/info/1018/99999.htm" target="_blank" title="【自检】测试通知标题">【自检】测试通知标题</a></span>
<span class="news_meta">2026-11-28</span></li>
</ul>'''
st, d = call("POST", "/api/notices/import", {"raw_text": html})
print(f"  [{st}] {json.dumps(d, ensure_ascii=False)[:400]}")

print()
print("=" * 70)
print("5) 选择器建议（用真实列表 HTML）")
print("=" * 70)
st, d = call("POST", "/api/sources/suggest", {"html": html})
print(f"  [{st}] {json.dumps(d, ensure_ascii=False)[:600]}")

print()
print("=" * 70)
print("6) 提示词预览 / 分类偏好 / token 预估")
print("=" * 70)
st, d = call("GET", "/api/ai/prompt/preview")
print(f"  prompt preview: [{st}] keys={list(d)[:8] if isinstance(d,dict) else d}")
st, d = call("GET", "/api/ai/preferences")
print(f"  preferences: [{st}] {json.dumps(d, ensure_ascii=False)[:200]}")
st, d = call("GET", "/api/ai/token-preview/85")
print(f"  token-preview: [{st}] {json.dumps(d, ensure_ascii=False)[:300] if isinstance(d,dict) else str(d)[:200]}")

print()
print("=" * 70)
print("7) 设置导出 / 数据库信息")
print("=" * 70)
st, d = call("GET", "/api/settings/db-info")
print(f"  db-info: [{st}] {json.dumps(d, ensure_ascii=False)[:400] if isinstance(d,dict) else str(d)[:200]}")
