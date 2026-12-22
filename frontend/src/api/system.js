import client from './client'

/**
 * 系统类接口：认证 / 同步 / 正文抓取 / 调度 / 设置 / 健康检查。
 *
 * 这几个域在前端是"后台状态"，统一放在 system store 里轮询，
 * 不像通知列表那样按需请求。
 */

// ---------------------------------------------------------------------
// 认证（backend/api/auth.py）
// ---------------------------------------------------------------------

/** 当前认证状态：ok / login_required / waf_blocked / unknown。 */
export function getAuthStatus() {
  return client.get('/auth/status')
}

/**
 * 弹出可见浏览器窗口让用户登录。
 *
 * ⚠️ 本接口不接受任何账号密码 —— 凭证只进入学校官方页面。
 * 立即返回 202，之后轮询 getLoginProgress()。
 */
export function startLogin(timeout = null) {
  return client.post('/auth/login', null, {
    params: timeout ? { timeout } : {},
  })
}

/** 登录进度：phase 变为 success / timeout / error 即表示结束。 */
export function getLoginProgress() {
  return client.get('/auth/login/status')
}

export function cancelLogin() {
  return client.post('/auth/login/cancel')
}

/** 用户说"我登录好了"时主动复检一次。 */
export function recheckAuth() {
  return client.post('/auth/check')
}

/** 把最小化的浏览器窗口还原。 */
export function restoreWindow() {
  return client.post('/auth/window/restore')
}

export function getBrowserStatus() {
  return client.get('/auth/browser')
}

// ---------------------------------------------------------------------
// 同步（backend/api/sync.py）
// ---------------------------------------------------------------------

export function syncAll(maxPages = null) {
  return client.post('/sync/all', null, {
    params: maxPages ? { max_pages: maxPages } : {},
  })
}

/** 同步进度快照。running=false 表示已结束。 */
export function getSyncStatus() {
  return client.get('/sync/status')
}

/** 同步单个源（阻塞等待完成）。 */
export function syncSource(sourceId) {
  return client.post(`/sync/source/${sourceId}`)
}

// ---------------------------------------------------------------------
// 正文抓取（backend/api/content.py）
// ---------------------------------------------------------------------

export function fetchContent(budget = null) {
  return client.post('/content/fetch', budget ? { budget } : null)
}

export function getContentStatus() {
  return client.get('/content/status')
}

export function cancelContent() {
  return client.post('/content/cancel')
}

/** 抓取单条正文（同步执行，详情抽屉里的"重新抓取"）。 */
export function fetchOneContent(noticeId) {
  return client.post(`/content/fetch/${noticeId}`)
}

export function getAttachments(noticeId) {
  return client.get(`/content/attachments/${noticeId}`)
}

// ---------------------------------------------------------------------
// 调度（backend/api/scheduler.py）
// ---------------------------------------------------------------------

export function getSchedulerStatus() {
  return client.get('/scheduler/status')
}

/** 立即同步一次。不做跳过判断 —— 用户主动点了就该有明确反馈。 */
export function runSchedulerNow() {
  return client.post('/scheduler/run')
}

export function setSyncInterval(minutes) {
  return client.post('/scheduler/interval', { minutes })
}

export function resetSyncInterval() {
  return client.post('/scheduler/reset-interval')
}

// ---------------------------------------------------------------------
// 设置（backend/api/settings.py）
// ---------------------------------------------------------------------

/** 读取设置。API Key 返回掩码，绝不回传明文。 */
export function getSettings() {
  return client.get('/settings')
}

export function updateSettings(body) {
  return client.put('/settings', body)
}

export function resetSettings() {
  return client.post('/settings/reset')
}

export function getDbInfo() {
  return client.get('/settings/db-info')
}

export function importDbFile(dbBase64, mode = 'merge') {
  return client.post('/settings/import-db', { db_base64: dbBase64, mode })
}

export function seedWorkspaceDb() {
  return client.post('/settings/seed-workspace')
}

// ---------------------------------------------------------------------
// 系统
// ---------------------------------------------------------------------

/** 数据库连通性、数据量、AI 配置状态。 */
export function getHealth() {
  return client.get('/health')
}

/** 检查 GitHub Release 新版本。 */
export function checkAppUpdate({ force = false, auto = false, repo = '' } = {}) {
  const params = {}
  if (force) params.force = true
  if (auto) params.auto = true
  if (repo && repo.trim()) params.repo = repo.trim()
  return client.get('/settings/update-check', { params })
}
