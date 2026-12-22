import client from './client'

/** 通知列表与详情。对应 backend/api/notices.py */

/**
 * 查询通知列表。
 * @param {object} params - source_id / category / status / unread_only /
 *   starred_only / deadline_within / search / sort / order / page / page_size
 */
export function listNotices(params = {}) {
  // 去掉空值，避免 ?category=&search= 这类无意义参数
  const clean = Object.fromEntries(
    Object.entries(params).filter(([, v]) => v !== null && v !== undefined && v !== '')
  )
  return client.get('/notices', { params: clean })
}

/** 统计概览：未读数、各分类数量、AI 进度、7 天内截止数。 */
export function getStats() {
  return client.get('/notices/stats')
}

/** 单条通知详情（含正文）。 */
export function getNotice(id) {
  return client.get(`/notices/${id}`)
}

/** 更新阅读状态：unread / read / starred / ignored。 */
export function setStatus(id, status) {
  return client.patch(`/notices/${id}`, { status })
}

/** 批量更新状态。 */
export function setStatusBulk(ids, status) {
  return client.post('/notices/batch-status', { ids, status })
}
