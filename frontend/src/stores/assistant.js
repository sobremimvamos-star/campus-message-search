import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import * as api from '@/api/assistant'
import { useCalendarStore } from '@/stores/calendar'
import { useCapturesStore } from '@/stores/captures'
import { useNoticesStore } from '@/stores/notices'
import { useUiStore } from '@/stores/ui'

/**
 * 助手「小通」。
 *
 * =====================================================================
 * 对话历史存在前端
 * =====================================================================
 *
 * 后端不存历史，每次请求带上完整消息列表。理由见 api/assistant.js。
 * 这里只保留最近若干轮 —— 既省 token，也避免很久以前的话题
 * 干扰当前上下文。
 *
 * =====================================================================
 * 表情状态是派生出来的，不是手动设的
 * =====================================================================
 *
 * 公仔的表情取决于"当前在干什么"和"有没有紧急通知"：
 *
 *     正在请求        → thinking
 *     请求失败        → worried
 *     刚给出答案      → happy（短暂）
 *     有 3 天内截止   → alert
 *     其余            → idle
 *
 * 优先级从上到下。这样调用方只管发消息，不用操心表情。
 */
export const useAssistantStore = defineStore('assistant', () => {
  const notices = useNoticesStore()
  const ui = useUiStore()

  /** 展开的对话面板是否打开。 */
  const open = ref(false)

  /** 最近若干轮消息。 */
  const messages = ref([])

  /** 正在等回复。 */
  const busy = ref(false)

  /** 助手状态（模式、工具）。 */
  const status = ref({ mode: 'rules', available: true, hint: '' })

  /** 待用户确认的写操作。 */
  const pendingAction = ref(null)

  /** 短暂的表情覆盖（如答完后的 happy）。 */
  const mood = ref('')
  let moodTimer = null

  /**
   * 当前对话挂在哪条通知上。
   *
   * 用户在详情抽屉里点「问小通」时设上，之后他说"这条"指的就是它。
   * 关掉面板不清空 —— 用户可能还想接着问同一条。
   */
  const contextNoticeId = ref(null)

  /** 输入框里的预填内容。 */
  const prefill = ref('')

  const MAX_TURNS = 8

  // -------------------------------------------------------------------
  // 派生
  // -------------------------------------------------------------------
  /**
   * 有几天内截止的通知？用来决定要不要"着急"。
   *
   * ⚠️ 分两档，不是只看一个 7 天的数字。
   *    界面上的紧迫度本来就是两级的（≤3 天红、≤7 天黄），
   *    只给一个 7 天窗口的话，"还有 2 天"和"还有 6 天"会被同等对待 ——
   *    而实际紧迫程度差一倍，公仔就会**持续地无差别着急**，
   *    久了用户就不当回事了（警报疲劳）。
   */
  const urgentCount = computed(() => notices.stats.due_urgent || 0)
  const soonCount = computed(() => notices.stats.due_soon || 0)

  /** 公仔当前的表情。优先级：临时表情 > 忙碌 > 紧急 > 临近 > 常态。 */
  const mascotState = computed(() => {
    if (mood.value) return mood.value
    if (busy.value) return 'thinking'
    if (urgentCount.value > 0) return 'alert'
    if (soonCount.value > 0) return 'soon'
    return 'idle'
  })

  /**
   * 角标数字与颜色。
   *
   * 紧急用红色、临近用琥珀色 —— 和列表里的倒计时徽标同一套语义色。
   */
  const badgeCount = computed(() => {
    if (mascotState.value === 'alert') return urgentCount.value
    if (mascotState.value === 'soon') return soonCount.value
    return 0
  })

  const badgeTone = computed(() =>
    mascotState.value === 'alert' ? 'urgent' : 'soon'
  )

  const configured = computed(() => status.value.mode === 'llm')

  // -------------------------------------------------------------------
  // 动作
  // -------------------------------------------------------------------
  async function loadStatus() {
    try {
      status.value = await api.getAssistantStatus()
    } catch {
      /* 拿不到就用默认值，助手仍可用 */
    }
  }

  function toggle() {
    open.value = !open.value
    if (open.value && !messages.value.length) {
      greet()
    }
  }

  function show() {
    open.value = true
    if (!messages.value.length) greet()
  }

  function hide() {
    open.value = false
  }

  /** 开场白。顺便告诉用户当前能用哪种模式。 */
  function greet() {
    const hint = configured.value
      ? '有什么想问的？比如「这周要交什么」。'
      : '有什么想问的？没配大模型也能问结构化的，比如「这周要交什么」「奖学金有哪些」。'
    messages.value = [{ role: 'assistant', content: `我是小通。${hint}` }]
  }

  function clear() {
    messages.value = []
    pendingAction.value = null
    greet()
  }

  function _setMood(m, ms = 1800) {
    clearTimeout(moodTimer)
    mood.value = m
    moodTimer = setTimeout(() => (mood.value = ''), ms)
  }

  /**
   * 最近一条带编号的助手消息里的 citations。
   *
   * 「把第 1 条标记为已读」里的"第 1 条"要靠它才能映射回真实通知 id ——
   * 规则模式没有上下文历史，只能从请求里拿到这份编号表。
   */
  function lastCitations() {
    for (let i = messages.value.length - 1; i >= 0; i--) {
      const m = messages.value[i]
      if (m.role === 'assistant' && m.citations?.length) return m.citations
    }
    return []
  }

  /**
   * 发一条消息。
   *
   * @param {string} text
   * @param {object} [context] 界面上下文，如 { notice_id: 当前打开的通知 }
   */
  async function send(text, context = null) {
    const content = String(text || '').trim()
    if (!content || busy.value) return

    // 上下文 = 当前打开的通知 + 上一次回答的编号表
    const ctx = { ...(context || {}) }
    if (!ctx.notice_id && contextNoticeId.value) ctx.notice_id = contextNoticeId.value
    if (!ctx.citations) {
      const c = lastCitations()
      if (c.length) ctx.citations = c
    }
    const hasContext = Object.keys(ctx).length > 0

    messages.value.push({ role: 'user', content })
    busy.value = true

    try {
      const res = await api.chat(
        messages.value.map((m) => ({ role: m.role, content: m.content })),
        hasContext ? ctx : null
      )

      messages.value.push({
        role: 'assistant',
        content: res.reply,
        citations: res.citations || [],
        mode: res.mode,
      })

      pendingAction.value = res.pending_action || null

      // 只保留最近若干轮，且保证第一条是用户消息
      if (messages.value.length > MAX_TURNS * 2) {
        let trimmed = messages.value.slice(-MAX_TURNS * 2)
        while (trimmed.length && trimmed[0].role !== 'user') trimmed = trimmed.slice(1)
        messages.value = trimmed
      }

      if (!res.pending_action) _setMood('happy')
    } catch (e) {
      messages.value.push({
        role: 'assistant',
        content: `出错了：${e.message}`,
        error: true,
      })
      _setMood('worried', 2600)
    } finally {
      busy.value = false
    }
  }

  /** 用户点了确认 —— 真正执行写操作。 */
  async function confirmAction() {
    const action = pendingAction.value
    if (!action) return

    try {
      const res = await api.runAction(action)
      ui.success(res.message || '已完成')
      pendingAction.value = null
      messages.value.push({ role: 'assistant', content: `✅ ${res.message}` })
      _setMood('happy')

      // 数据变了 → 刷新列表和统计（若是日历写入 / 微信同步则同步刷新）
      if (action.kind === 'add_calendar_task' || action.kind === 'sync_wechat_tasks') {
        const cal = useCalendarStore()
        cal.loadMonth(cal.month)
      }
      if (action.kind === 'sync_wechat_tasks') {
        const cap = useCapturesStore()
        cap.load(cap.statusFilter)
      }
      notices.load()
      notices.loadStats()
      if (action.notice_id && notices.current?.id === action.notice_id) {
        notices.refreshOpenDetail()
      }
    } catch (e) {
      ui.error(`操作失败：${e.message}`)
      _setMood('worried', 2600)
    }
  }

  function cancelAction() {
    pendingAction.value = null
    messages.value.push({ role: 'assistant', content: '好的，那就不改了。' })
  }

  /** 点引用编号 → 打开那条通知。 */
  function openCitation(id) {
    const target =
      notices.items.find((n) => n.id === id) || { id, title: `通知 #${id}` }
    notices.open(target)
  }

  /**
   * 从详情抽屉发起提问。
   *
   * 做三件事：挂上通知上下文、打开面板、预填一句问题。
   * **不自动发送** —— 用户可能想换个问法，直接发出去反而唐突。
   */
  function askAbout(notice) {
    contextNoticeId.value = notice?.id ?? null
    open.value = true
    if (!messages.value.length) greet()
    prefill.value = '这条通知讲什么？'
  }

  return {
    open,
    messages,
    busy,
    status,
    pendingAction,
    mascotState,
    badgeCount,
    badgeTone,
    urgentCount,
    soonCount,
    configured,
    contextNoticeId,
    prefill,
    loadStatus,
    toggle,
    show,
    hide,
    greet,
    clear,
    send,
    confirmAction,
    cancelAction,
    openCitation,
    askAbout,
  }
})
