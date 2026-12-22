import client from './client'

/** 助手「小通」。对应 backend/api/assistant.py */

/** 助手状态：当前是规则模式还是模型模式、能用哪些工具。 */
export function getAssistantStatus() {
  return client.get('/assistant/status')
}

/**
 * 说一句话。
 *
 * ⚠️ **对话历史由前端保管**，每次带上完整消息列表。
 * 后端不存历史 —— 这是个单机应用，用户就一个，
 * 把历史放后端要建表、要处理并发、要考虑清理，
 * 而前端本来就持有这份数据（要渲染出来）。少一层状态少一类 bug。
 *
 * @param {Array<{role: 'user'|'assistant', content: string}>} messages
 * @param {object} [context] 界面上下文，如 { notice_id: 42 }
 */
export function chat(messages, context = null) {
  return client.post('/assistant/chat', { messages, context })
}

/**
 * 执行助手提议、用户已确认的操作。
 *
 * 写操作分两步：`chat` 返回的 pending_action 只是"我打算这么做"，
 * 真正执行要调这个接口。中间隔着用户点确认。
 */
export function runAction(action) {
  return client.post('/assistant/action', action)
}

/** 助手能用的工具（调试 / 答辩演示用）。 */
export function listTools() {
  return client.get('/assistant/tools')
}
