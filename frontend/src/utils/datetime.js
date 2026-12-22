/**
 * 日期与倒计时。
 *
 * ⚠️ 时区陷阱（原型里踩过）：
 *     new Date('2026-10-05') 会被当成 **UTC** 零点解析，
 *     而 new Date() 是本地时间。在东八区，本地 10-04 晚上 8 点
 *     算出来就是"今天截止"，差了一天。
 *     所以这里手工构造本地零点，再做差 —— 结果永远精确。
 */

/** 'YYYY-MM-DD' → 本地时区当天 00:00。非法输入返回 null。 */
export function parseLocalDate(value) {
  if (!value) return null
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value))
  if (!m) return null
  return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
}

/** 今天的本地零点。 */
export function todayStart() {
  const now = new Date()
  return new Date(now.getFullYear(), now.getMonth(), now.getDate())
}

/** 距截止还有几天。今天截止 = 0，已过期为负数，无截止时间为 null。 */
export function daysLeft(deadline) {
  const target = parseLocalDate(deadline)
  if (!target) return null
  return Math.round((target - todayStart()) / 86400000)
}

/**
 * 倒计时徽标。
 *
 * 阈值见 DESIGN.md 9.3：≤3 天红（紧迫）、≤7 天黄（临近）、其余灰（一般）。
 * 已过期单独一档 —— 不能和"今天截止"混在一起，否则用户会漏看。
 */
export function deadlineBadge(deadline) {
  const n = daysLeft(deadline)
  if (n === null) return null

  // text 给列表里的窄徽标用（左栏只有 64px），full 给详情抽屉用
  if (n < 0) return { level: 'overdue', days: n, text: `过期 ${-n} 天`, full: `已过期 ${-n} 天` }
  if (n === 0) return { level: 'urgent', days: 0, text: '今天截止', full: '今天截止' }
  if (n <= 3) return { level: 'urgent', days: n, text: `还有 ${n} 天`, full: `还有 ${n} 天截止` }
  if (n <= 7) return { level: 'soon', days: n, text: `还有 ${n} 天`, full: `还有 ${n} 天截止` }
  return { level: 'later', days: n, text: `还有 ${n} 天`, full: `还有 ${n} 天截止` }
}

/** 徽标的语义色类名。 */
export const BADGE_CLASS = {
  overdue: 'bg-urgent-soft text-urgent',
  urgent: 'bg-urgent-soft text-urgent',
  soon: 'bg-soon-soft text-soon',
  later: 'bg-surface-3 text-ink-3',
}

/** '2026-09-30' → '09-30'（列表里省地方，年份通常同一年）。 */
export function shortDate(value) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value || ''))
  return m ? `${m[2]}-${m[3]}` : ''
}

/** 相对日期：今天 / 昨天 / 3 天前 / 2026-09-30。 */
export function relativeDate(value) {
  const d = parseLocalDate(value)
  if (!d) return ''

  const n = Math.round((todayStart() - d) / 86400000)
  if (n === 0) return '今天'
  if (n === 1) return '昨天'
  if (n > 1 && n <= 30) return `${n} 天前`
  if (n === -1) return '明天'
  if (n < -1 && n >= -30) return `${-n} 天后`
  return String(value).slice(0, 10)
}

/** 完整时间戳 → 'YYYY-MM-DD HH:MM'。 */
export function formatDateTime(value) {
  if (!value) return ''
  return String(value).replace('T', ' ').slice(0, 16)
}

/** 'ISO 时间戳' → '刚刚 / N 分钟前 / N 小时前 / N 天前'。 */
export function humanizeSince(value) {
  if (!value) return '从未'
  const t = new Date(value)
  if (Number.isNaN(t.getTime())) return '未知'

  const seconds = Math.floor((Date.now() - t.getTime()) / 1000)
  if (seconds < 0) return '刚刚'
  if (seconds < 60) return '刚刚'
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`
  return `${Math.floor(seconds / 86400)} 天前`
}

/** 秒数 → '23 秒' / '2 分 5 秒'。用于登录等待计时。 */
export function formatDuration(seconds) {
  const s = Math.max(0, Math.floor(seconds))
  if (s < 60) return `${s} 秒`
  const m = Math.floor(s / 60)
  const rest = s % 60
  return rest ? `${m} 分 ${rest} 秒` : `${m} 分`
}
