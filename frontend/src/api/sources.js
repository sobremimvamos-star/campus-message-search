import client from './client'

/** 信息源与健康看板。对应 backend/api/sources.py */

export function listSources(enabledOnly = false) {
  return client.get('/sources', { params: { enabled_only: enabledOnly } })
}

/** 健康看板汇总（异常源数量、需用户操作的源、各源状态）。 */
export function getDashboard() {
  return client.get('/sources/dashboard')
}

export function getSource(id) {
  return client.get(`/sources/${id}`)
}

export function getSourceLogs(id, limit = 20) {
  return client.get(`/sources/${id}/logs`, { params: { limit } })
}

export function createSource(body) {
  return client.post('/sources', body)
}

export function updateSource(id, body) {
  return client.put(`/sources/${id}`, body)
}

export function deleteSource(id) {
  return client.delete(`/sources/${id}`)
}

// ---------------------------------------------------------------------
// 可视化选择器
// ---------------------------------------------------------------------

/**
 * 用给定的一组选择器试解析 HTML。
 *
 * ⚠️ 不联网：HTML 由前端提供。所以即使登录失效也能调选择器。
 */
export function previewSelectors({ html, selectors = {}, baseUrl = '' }) {
  return client.post('/sources/preview', {
    html,
    selectors,
    base_url: baseUrl,
  })
}

/** 分析 HTML，自动推荐一组选择器。 */
export function suggestSelectors({ html, baseUrl = '' }) {
  return client.post('/sources/suggest', { html, base_url: baseUrl })
}

/**
 * 取信息源的列表页 HTML（需要浏览器可用且已登录）。
 * 失败时会抛出 409，前端据此提示改用"粘贴 HTML"。
 */
export function fetchSourceHtml(id) {
  return client.get(`/sources/${id}/html`)
}
