import client from './client'

/** AI 层。对应 backend/api/ai.py */

/** AI 是否可用、队列积压、提示词版本、worker 状态。 */
export function getAiStatus() {
  return client.get('/ai/status')
}

/** 可用分类枚举（来自后端 ALLOWED_CATEGORIES，前端不硬编码）。 */
export function getCategories() {
  return client.get('/ai/categories')
}

/** 立即分析指定通知。force=true 时同步等待结果。 */
export function analyze(noticeIds, force = false) {
  return client.post('/ai/analyze', { notice_ids: noticeIds, force })
}

/** 把全部未分析的通知排入队列。 */
/**
 * 把通知排入分析队列。
 *
 * @param {number} limit 最多排队多少条
 * @param {boolean} reanalyze 连已分析过的也重跑。
 *   **配好 API Key 之后要传 true** —— 否则之前用规则引擎分析过的
 *   通知不会重跑，用户会觉得"配了 Key 怎么没变化"。
 */
export function analyzePending(limit = 500, reanalyze = false) {
  return client.post('/ai/analyze/pending', null, {
    params: { limit, reanalyze },
  })
}

export function retryOne(noticeId) {
  return client.post(`/ai/retry/${noticeId}`)
}

export function retryFailed() {
  return client.post('/ai/retry-failed')
}

/**
 * 手动修正分类 —— 会触发偏好学习（见 DESIGN.md：改一条只学标题关键词，
 * 同一单位改满 2 条才学单位规则）。
 */
export function fixCategory(noticeId, category) {
  return client.patch(`/ai/notices/${noticeId}/category`, { category })
}

export function listPreferences() {
  return client.get('/ai/preferences')
}

export function deletePreference(ruleId) {
  return client.delete(`/ai/preferences/${ruleId}`)
}

export function togglePreference(ruleId, enabled) {
  return client.patch(`/ai/preferences/${ruleId}`, null, { params: { enabled } })
}

/** 测试 LLM 连接。不传 config 就用已保存的设置测。 */
export function testLlm(config = null) {
  return client.post('/ai/test', config)
}

/** 拉取服务商可用模型列表（GET /models）。不传某项则回退已保存设置。 */
export function listLlmModels(config = null) {
  return client.post('/ai/models', config)
}

export function listPrompts() {
  return client.get('/ai/prompts')
}

export function selectPrompt(version) {
  return client.post('/ai/prompts/select', null, { params: { version } })
}

export function previewPrompt(noticeId = null) {
  return client.get('/ai/prompt/preview', {
    params: noticeId ? { notice_id: noticeId } : {},
  })
}

/** 展示智能截断省了多少 token。 */
export function tokenPreview(noticeId) {
  return client.get(`/ai/token-preview/${noticeId}`)
}
