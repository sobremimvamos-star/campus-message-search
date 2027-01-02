import client from './client'

/**
 * 微信消息桥接接口（backend/api/wechat.py）。
 *
 * 初始化/建快照都是**后台任务**：POST 立即返回 job，之后轮询 getStatus()
 * 看 status.job（正在跑的）或 status.last_job（上次的）。
 */

export function getStatus() {
  return client.get('/wechat/status')
}

/** 起一个初始化任务（取密钥 + 自检）。已有任务在跑时返回同一个。 */
export function initWechat(dbDir = null) {
  return client.post('/wechat/init', dbDir ? { db_dir: dbDir } : null)
}

export function getInitStatus() {
  return client.get('/wechat/init/status')
}

/** 建/刷新快照，并自动切换到"查快照"。 */
export function buildSnapshot() {
  return client.post('/wechat/snapshot')
}

/** 关闭快照，改回查真库。 */
export function turnOffSnapshot() {
  return client.post('/wechat/snapshot/off')
}

/** 删除快照目录，释放磁盘空间。 */
export function deleteSnapshot() {
  return client.delete('/wechat/snapshot')
}

// 只读查询（调试/演示用，助手工具走同一套 service）
export function listChats(limit = 10) {
  return client.get('/wechat/chats', { params: { limit } })
}

/** 按关键词模糊筛选群聊与联系人（输入自动补全用）。 */
export function findChats(query = '', limit = 20) {
  return client.get('/wechat/chats/search', { params: { query, limit } })
}

export function searchMessages(query, chat = '', limit = 10) {
  return client.get('/wechat/search', { params: { query, chat, limit } })
}

export function getHistory(chat, limit = 20) {
  return client.get('/wechat/history', { params: { chat, limit } })
}

/** 从指定微信群拉取近期消息，过滤闲聊并抽取截止日送入待分配池/日历。 */
export function ingestChat(payload) {
  // 解密大库（约 10s）+ 批量 AI 梳理（最多 20s）易超过默认 30s 超时
  return client.post('/wechat/ingest', payload, { timeout: 75000 })
}

/** 读取多个固定群的定时拉取配置与调度状态。 */
export function getWatchConfig() {
  return client.get('/wechat/watch')
}

/** 保存多个固定群的定时拉取配置（间隔单位：分钟，15–1440）。 */
export function saveWatchConfig(payload) {
  return client.put('/wechat/watch', payload)
}

/** 立即批量拉取所有已配置的关注群。 */
export function runWatchNow() {
  return client.post('/wechat/watch/run', null, { timeout: 120000 })
}
