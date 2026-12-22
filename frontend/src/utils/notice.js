/**
 * 通知的展示层派生状态。
 *
 * 这一层只做"这条通知该怎么显示"的判断，不改变数据本身。
 */

/** 规则引擎摘要的截断上限，与 backend/ai/rule_engine.py 的 max_len 保持一致。 */
const RULE_ENGINE_SUMMARY_MAX = 60

/**
 * AI 摘要是否只是标题的复述。
 *
 * 为什么会出现：规则引擎（未配大模型时的兜底）没有概括能力，
 * 正文缺失时它的策略就是"退化为标题"（见 backend/ai/rule_engine.py
 * 的 `make_summary`：`return title[:max_len]`）。
 *
 * 界面上照原样渲染，卡片会出现"标题 + 同一句话"的重复行，看着像 bug。
 * 识别出来改成一句有信息量的说明，比重复标题有用得多。
 */
export function summaryIsJustTitle(notice) {
  const summary = notice?.ai_summary
  const title = notice?.title
  if (!summary || !title) return false
  // 规则引擎按 60 字截断，超过这个长度的摘要不可能是它生成的
  if (summary.length > RULE_ENGINE_SUMMARY_MAX) return false
  return title.startsWith(summary)
}

/**
 * 这条通知的 AI 分析处于什么状态，用于决定卡片右侧显示什么。
 *
 * 返回值：
 *   summary   有真正有信息量的摘要
 *   title_only 摘要是标题的复述（正文没抓到）→ 提示用户去抓正文
 *   pending   还在分析
 *   failed    分析失败
 */
export function aiDisplayState(notice) {
  if (!notice) return 'pending'
  if (notice.ai_summary) {
    return summaryIsJustTitle(notice) ? 'title_only' : 'summary'
  }
  if (notice.ai_status === 'failed') return 'failed'
  return 'pending'
}

/** 分类：AI 分类优先，未分析时回退站点栏目（与后端列表接口同一逻辑）。 */
export function noticeCategory(notice) {
  return notice?.ai_category || notice?.site_category || ''
}
