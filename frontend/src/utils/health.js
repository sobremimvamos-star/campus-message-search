/**
 * 源健康状态 → 展示样式。
 *
 * 状态枚举与中文说明见 backend/repository/source_repo.py 的 HealthStatus / HEALTH_TEXT。
 * 前端不重新措辞 —— 后端已经给了一句人话，直接显示，避免两边说法不一致。
 */

export const HEALTH_STYLE = {
  healthy: { dot: 'bg-ok', text: 'text-ok', label: '运行正常' },
  degraded: { dot: 'bg-soon', text: 'text-soon', label: '正在重试' },
  failed: { dot: 'bg-urgent', text: 'text-urgent', label: '同步失败' },
  parse_suspect: { dot: 'bg-soon', text: 'text-soon', label: '结构可能已变' },
  login_required: { dot: 'bg-urgent', text: 'text-urgent', label: '需要登录' },
  waf_blocked: { dot: 'bg-soon', text: 'text-soon', label: '被安全策略拦截' },
  unknown: { dot: 'bg-ink-3', text: 'text-ink-3', label: '尚未同步' },
}

const FALLBACK = HEALTH_STYLE.unknown

export function healthStyle(status) {
  return HEALTH_STYLE[status] || FALLBACK
}

/** 侧栏用的短标签（"运行正常" 太长）。 */
export const HEALTH_SHORT = {
  healthy: '正常',
  degraded: '重试中',
  failed: '失败',
  parse_suspect: '待检查',
  login_required: '需登录',
  waf_blocked: '被拦截',
  unknown: '未同步',
}

export function healthShort(status) {
  return HEALTH_SHORT[status] || '未知'
}

/** 状态的严重程度排序（看板里需要用户处理的排最前）。 */
export const HEALTH_RANK = {
  login_required: 0,
  parse_suspect: 0,
  failed: 1,
  waf_blocked: 1,
  degraded: 1,
  unknown: 2,
  healthy: 3,
}

export function healthRank(status) {
  return HEALTH_RANK[status] ?? 2
}
