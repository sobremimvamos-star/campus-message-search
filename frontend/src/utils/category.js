/**
 * 分类 → 配色。固定映射，不允许在组件里随手挑颜色。
 *
 * 来源：DESIGN.md 9.3 的「分类标签配色」表。
 * 后端有两个分类体系（见 backend/ai/schema.py 与源站栏目），
 * 所以这里的键是两者的并集 —— 列表在 AI 未完成时会回退显示站点栏目。
 */

export const CATEGORY_STYLE = {
  // AI 分类（backend/ai/schema.py ALLOWED_CATEGORIES）
  教务: { tag: 'bg-cat-blue-soft text-cat-blue', dot: 'bg-cat-blue' },
  竞赛: { tag: 'bg-cat-red-soft text-cat-red', dot: 'bg-cat-red' },
  讲座: { tag: 'bg-cat-teal-soft text-cat-teal', dot: 'bg-cat-teal' },
  奖学金: { tag: 'bg-cat-amber-soft text-cat-amber', dot: 'bg-cat-amber' },
  科研: { tag: 'bg-cat-violet-soft text-cat-violet', dot: 'bg-cat-violet' },
  就业: { tag: 'bg-cat-blue-soft text-cat-blue', dot: 'bg-cat-blue' },
  活动: { tag: 'bg-cat-green-soft text-cat-green', dot: 'bg-cat-green' },
  行政: { tag: 'bg-cat-slate-soft text-cat-slate', dot: 'bg-cat-slate' },
  其他: { tag: 'bg-cat-slate-soft text-cat-slate', dot: 'bg-cat-slate' },

  // 站点自带栏目（公文通聚合页的五个子栏目）
  学工: { tag: 'bg-cat-teal-soft text-cat-teal', dot: 'bg-cat-teal' },
  校园: { tag: 'bg-cat-green-soft text-cat-green', dot: 'bg-cat-green' },
}

const FALLBACK = { tag: 'bg-cat-slate-soft text-cat-slate', dot: 'bg-cat-slate' }

/** 取分类的配色类名。未知分类走灰色兜底，不抛异常。 */
export function categoryStyle(category) {
  return CATEGORY_STYLE[category] || FALLBACK
}

/**
 * 分类的展示顺序。
 *
 * 不按后端返回的 count 排序 —— 顺序每次刷新都变会让用户找不到东西。
 * 固定顺序 = 肌肉记忆，这是信息密集型工具的基本要求。
 */
export const CATEGORY_ORDER = [
  '教务',
  '科研',
  '竞赛',
  '讲座',
  '奖学金',
  '就业',
  '活动',
  '行政',
  '学工',
  '校园',
  '其他',
]

/** 按固定顺序排列分类列表，未知分类排在最后。 */
export function sortCategories(list) {
  return [...list].sort((a, b) => {
    const ia = CATEGORY_ORDER.indexOf(a.category)
    const ib = CATEGORY_ORDER.indexOf(b.category)
    return (ia < 0 ? 999 : ia) - (ib < 0 ? 999 : ib)
  })
}
