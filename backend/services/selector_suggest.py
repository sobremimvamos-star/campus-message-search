"""自动推荐选择器 —— 从一段 HTML 里猜出列表结构。

=====================================================================
为什么需要它
=====================================================================

可视化选择器的目标是"不写代码，点三下就能加一个新网站"。
但让用户从**空白**开始配置：容器、条目、标题、链接、日期、单位、栏目、
附件 —— 八个字段，任何一个填错就抓不到东西。

自动推荐的作用是给一个**接近正确**的起点：
用户只需要在推荐结果上微调，而不是从零开始。

=====================================================================
⚠️ 推荐的只是"建议"
=====================================================================

猜出来的选择器**必须经用户确认**再保存。
这不是流程啰嗦，是因为猜错时的表现很隐蔽：
保存成功、同步时抓到 0 条、健康看板报 PARSE_SUSPECT ——
而用户根本不知道是自己配错了还是网站改版了。

=====================================================================
算法（启发式，不追求通用）
=====================================================================

1. 找"重复出现的兄弟元素"：同一个父节点下，tag + class 相同的子元素 ≥ N 个
2. 打分：条目数、有多少条含链接、有没有像日期的文本
3. 取分最高的一组，再在条目内部找各个字段

真实站点上这套规则命中率不错，因为列表页几乎都是这个结构。
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from bs4 import BeautifulSoup, Tag

# 少于这么多个"兄弟"，不算列表（大概是导航栏、页脚之类）
_MIN_ITEMS = 4

# 最多看多少个候选组（HTML 大时避免太慢）
_MAX_GROUPS = 60

# 日期样式，用来找日期列
_DATE_RE = re.compile(r"\d{4}\s*[-/年]\s*\d{1,2}\s*[-/月]\s*\d{1,2}")

# 单位名结尾，用来找发布单位列
_UNIT_RE = re.compile(r"(部|院|处|中心|室|委|会|馆|学院|办公室|系|所)$")

# 站点栏目的常见取值
_SITE_CATEGORIES = {"教务", "科研", "行政", "学工", "校园", "通知公告", "新闻"}


# ======================================================================
# 选择器生成
# ======================================================================
def _self_selector(el: Tag) -> str:
    """元素自身的简单选择器（tag.class 或 #id）。"""
    if el.get("id"):
        return f"#{el['id']}"
    tag = el.name or "*"
    classes = [c for c in (el.get("class") or []) if c]
    return tag + "".join(f".{c}" for c in classes)


def _group_selector(members: list[Tag]) -> str:
    """给一组同构元素生成**匹配全部**的选择器。

    ⚠️ 不能用 id，也不能直接用第一个元素的 `tag.class` 了事：
       真实页面里列表项常带 `id="line_u6_0"` 这种唯一 id，
       用 id 生成的选择器只能匹配到**第一条** ——
       于是"推荐成功、预览只有 1 条"，用户还以为页面只有一条通知。

       所以这里用**所有成员共有的** tag + class。

    实测教训（2026-11-29）：第一版直接复用了 `_self_selector(members[0])`，
    在真实公文通列表页上生成了 `#line_u6_0`，解析结果只有 1 条。
    """
    if not members:
        return "*"

    tag = members[0].name or "*"
    # 取所有成员都有的 class
    common: set[str] | None = None
    for m in members:
        classes = {c for c in (m.get("class") or []) if c}
        common = classes if common is None else (common & classes)

    common = sorted(common or [])
    if common:
        return tag + "".join(f".{c}" for c in common)

    # 没有共有 class：退化为纯 tag（可能误伤，但至少能匹配上）
    return tag


def _path_from(root: Tag, el: Tag) -> str:
    """从 root 往下到 el 的路径选择器，如 `div.width04 a`。

    中间层用 `>` 还是空格？这里用空格（后代选择器）——
    与博达 CMS 的真实写法一致（`div.width04 a`），
    而且更宽松：中间多一层包装也不至于失效。
    """
    parts: list[str] = []
    node: Tag | None = el
    depth = 0

    while node is not None and node is not root and depth < 6:
        parts.append(_self_selector(node))
        node = node.parent if isinstance(node.parent, Tag) else None
        depth += 1

    parts.reverse()
    if not parts:
        return _self_selector(el)

    # 尽量缩短：从最短的尾部开始试，够用就行
    for start in range(len(parts)):
        candidate = " ".join(parts[start:])
        try:
            found = root.select(candidate)
        except Exception:  # noqa: BLE001 - 非法选择器直接跳过
            continue
        if len(found) == 1 and found[0] is el:
            return candidate

    return " ".join(parts)


def _global_selector(el: Tag, soup: BeautifulSoup) -> str:
    """全页可用的选择器（用于容器）。"""
    sel = _self_selector(el)
    try:
        if len(soup.select(sel)) >= 1:
            return sel
    except Exception:  # noqa: BLE001
        pass
    return el.name or "*"


# ======================================================================
# 找重复组
# ======================================================================
def _find_groups(soup: BeautifulSoup) -> list[dict[str, Any]]:
    """找出所有"重复兄弟"候选组。"""
    groups: list[dict[str, Any]] = []

    for parent in soup.find_all(True):
        if not isinstance(parent, Tag):
            continue
        kids = [c for c in parent.children if isinstance(c, Tag)]
        if len(kids) < _MIN_ITEMS:
            continue

        buckets: dict[tuple[str, tuple[str, ...]], list[Tag]] = defaultdict(list)
        for k in kids:
            key = (k.name, tuple(sorted(k.get("class") or [])))
            buckets[key].append(k)

        for (tag, classes), members in buckets.items():
            if len(members) < _MIN_ITEMS:
                continue
            groups.append(
                {
                    "parent": parent,
                    "members": members,
                    "tag": tag,
                    "classes": classes,
                }
            )
            if len(groups) >= _MAX_GROUPS:
                return groups

    return groups


def _score(group: dict[str, Any]) -> float:
    """给候选组打分。"""
    members: list[Tag] = group["members"]
    n = len(members)

    score = float(n) * 0.3

    # 含链接的条目越多越像列表
    with_link = sum(1 for m in members if m.find("a"))
    score += (with_link / n) * 30

    # 有日期文本的越多越像通知列表
    with_date = sum(1 for m in members if _DATE_RE.search(m.get_text(" ", strip=True)))
    score += (with_date / n) * 40

    # 同一行里既有链接又有日期 → 强信号
    both = sum(
        1
        for m in members
        if m.find("a") and _DATE_RE.search(m.get_text(" ", strip=True))
    )
    score += (both / n) * 30

    # 条目太短（像导航链接）扣分
    avg_len = sum(len(m.get_text(strip=True)) for m in members) / n
    if avg_len < 8:
        score -= 20

    return score


# ======================================================================
# 字段推断
# ======================================================================
def _guess_title(row: Tag) -> Tag | None:
    """条目里最像标题的链接。"""
    links = [a for a in row.find_all("a") if a.get_text(strip=True) or a.get("title")]
    if not links:
        return None
    # 优先取带 title 属性的（博达就这么做），其次取文本最长的
    with_title = [a for a in links if a.get("title")]
    if with_title:
        return max(with_title, key=lambda a: len(a.get("title") or ""))
    return max(links, key=lambda a: len(a.get_text(strip=True)))


def _guess_date(row: Tag) -> Tag | None:
    """条目里最像日期的元素。"""
    best: Tag | None = None
    best_len = 10**9
    for el in row.find_all(True):
        text = el.get_text(" ", strip=True)
        if not text or len(text) > 40:
            continue
        if _DATE_RE.search(text):
            # 取最内层（文本最短）的那个，避免拿到整个行
            if len(text) < best_len:
                best, best_len = el, len(text)
    return best


def _guess_department(row: Tag, exclude: set[int]) -> Tag | None:
    """条目里最像发布单位的元素。"""
    for el in row.find_all(True):
        if id(el) in exclude:
            continue
        text = el.get_text(strip=True)
        if not text or len(text) > 30:
            continue
        if _UNIT_RE.search(text) and not _DATE_RE.search(text):
            return el
    return None


def _guess_category(row: Tag, exclude: set[int]) -> Tag | None:
    """条目里最像栏目的元素。"""
    for el in row.find_all(True):
        if id(el) in exclude:
            continue
        text = el.get_text(strip=True)
        if text in _SITE_CATEGORIES:
            return el
    return None


# ======================================================================
# 入口
# ======================================================================
def suggest_selectors(html: str) -> dict[str, Any]:
    """分析 HTML，给出一组推荐选择器。

    返回：

        {
          "ok": true,
          "selectors": {...},     # 可直接喂给 /preview
          "sample": [...],        # 用这套选择器试解析的前几条
          "confidence": "high" | "medium" | "low",
          "notes": "...",         # 给用户看的说明
        }

    猜不出来时 `ok` 为 false，`notes` 说明原因 ——
    不要返回一套瞎猜的选择器，那比没有更糟。
    """
    if not html or not html.strip():
        return {"ok": False, "selectors": {}, "notes": "HTML 是空的"}

    soup = BeautifulSoup(html, "lxml")
    groups = _find_groups(soup)
    if not groups:
        return {
            "ok": False,
            "selectors": {},
            "notes": (
                "没找到成组的重复元素。这个页面可能不是列表页，"
                "或者列表是用脚本渲染出来的（源码里没有真实条目）。"
            ),
        }

    best = max(groups, key=_score)
    members: list[Tag] = best["members"]

    # ---- 容器与条目 ----
    parent = best["parent"]
    container_sel = _global_selector(parent, soup)
    item_sel = _group_selector(members)

    # ---- 条目内部字段 ----
    title_el = _guess_title(members[0])
    if title_el is None:
        return {
            "ok": False,
            "selectors": {"container": container_sel, "item": item_sel},
            "notes": "找到了列表条目，但条目里没有链接（标题）。请手动点选。",
        }

    date_el = _guess_date(members[0])
    used = {id(title_el), id(date_el)}
    dept_el = _guess_department(members[0], used)
    if dept_el:
        used.add(id(dept_el))
    cat_el = _guess_category(members[0], used)

    selectors: dict[str, str] = {
        "container": container_sel,
        "item": item_sel,
        "title_link": _path_from(members[0], title_el),
    }
    if date_el is not None:
        selectors["date"] = _path_from(members[0], date_el)
    if dept_el is not None:
        selectors["department"] = _path_from(members[0], dept_el)
    if cat_el is not None:
        selectors["category"] = _path_from(members[0], cat_el)

    # 附件：条目里有 img 就沿用常见的写法
    if any(m.find("img") for m in members):
        selectors["attachment"] = "img"

    # ---- 置信度 ----
    found = len(members)
    has_date = "date" in selectors
    has_dept = "department" in selectors
    if found >= 10 and has_date and has_dept:
        confidence = "high"
    elif found >= 5 and (has_date or has_dept):
        confidence = "medium"
    else:
        confidence = "low"

    notes = f"找到 {found} 个条目"
    notes += "，含日期" if has_date else "，**没找到日期列**"
    notes += "，含单位" if has_dept else "，**没找到单位列**"
    if confidence != "high":
        notes += "。请检查下面的预览结果，必要时手动点选修正。"

    return {
        "ok": True,
        "selectors": selectors,
        "found": found,
        "confidence": confidence,
        "notes": notes,
    }
