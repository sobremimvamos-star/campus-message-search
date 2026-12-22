import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import * as api from '@/api/system'
import { getAiStatus } from '@/api/ai'

/**
 * 后台状态：认证 / 同步 / 正文抓取 / AI / 调度 / 健康。
 *
 * 为什么集中在一个 store 而不是各管各的：
 *   顶栏要同时显示"同步中 3/6"、"正文 12/40"、"AI 队列 5"，
 *   侧栏要显示源健康红点。这些状态彼此关联（同步完才会抓正文，
 *   抓完正文才会排队做 AI），分散到三个 store 会互相依赖成环。
 *
 * 轮询策略（见 refresh 的注释）：
 *   有任务在跑 → 4 秒一次，用户能看见进度在动；
 *   空闲       → 30 秒一次，几乎无开销，又能及时反映源健康变化。
 */
export const useSystemStore = defineStore('system', () => {
  const auth = ref({ auth_state: 'unknown', detail: '', browser: null, login: null })
  const sync = ref({ running: false, message: '' })
  const content = ref({ progress: {}, stats: {} })
  const ai = ref({ llm: {}, queue: {}, stats: {} })
  const scheduler = ref({})
  const health = ref(null)
  const lastError = ref('')
  const updateInfo = ref(null)
  const updateChecking = ref(false)
  const updateDismissed = ref(false)

  const login = ref({
    active: false,
    phase: 'idle',
    message: '',
    elapsed: 0,
    started_at: '',
  })

  /**
   * 任务纪元：每当**通知内容发生变化**时 +1。
   *
   * 收件箱 watch 这个值来刷新列表 —— 这样"数据变了 → 列表自动更新"
   * 是数据驱动的，不需要同步模块反过来调用列表模块（避免循环依赖）。
   *
   * ⚠️ 判据是后端给的 `database.revision`，**不是通知总数**。
   *
   * 最初用总数判断，结果只有"同步抓到新通知"能触发刷新：
   * 抓正文和 AI 分析都**不改变总数**，所以卡片上的 AI 摘要
   * 永远不会自己补上 —— 用户必须手动切筛选或刷新才能看到。
   * 这正好破坏了 DESIGN.md 9.2 承诺的「AI 标签淡入」。
   *
   * revision 由后端算（见 notice_repo.data_revision），
   * 覆盖总数 / ai_done / 正文数三个计数，
   * 且**不会因为标记已读而变**（那会让列表无谓地跳动）。
   */
  const taskEpoch = ref(0)

  /**
   * 用户是否主动关掉了登录引导页（"先看看已缓存的通知"）。
   *
   * 认证失效时自动切到引导页，但**不能强制** —— 用户有权先翻缓存内容。
   * 认证恢复后重置，下次失效时再自动弹出。
   */
  const loginGateDismissed = ref(false)

  let timer = null
  let loginTimer = null
  let lastRevision = null

  // -------------------------------------------------------------------
  // 派生状态
  // -------------------------------------------------------------------
  const authState = computed(() => auth.value.auth_state || 'unknown')

  /** 认证明确失效（不是"还没探测过"）。 */
  const needsLogin = computed(() => authState.value === 'login_required')

  /** 被 WAF 拦：用户无需操作，但要告知。 */
  const wafBlocked = computed(() => authState.value === 'waf_blocked')

  const syncRunning = computed(() => Boolean(sync.value.running))
  const contentRunning = computed(() => Boolean(content.value.progress?.running))
  const aiQueue = computed(() => ai.value.queue || {})
  const aiPending = computed(() => aiQueue.value.pending || 0)

  const llmConfigured = computed(() => Boolean(ai.value.llm?.configured))

  const noticeTotal = computed(() => health.value?.database?.notices ?? null)

  /** 是否有任何后台任务在跑（决定轮询频率与顶栏是否显示进度）。 */
  const busy = computed(
    () => syncRunning.value || contentRunning.value || aiPending.value > 0
  )

  /** 顶栏的一句话进度。没有任务时返回空串。 */
  const activityText = computed(() => {
    if (syncRunning.value) {
      const p = sync.value
      const page = p.max_pages ? ` ${p.current_page}/${p.max_pages} 页` : ''
      return `同步中${page}`
    }
    if (contentRunning.value) {
      const p = content.value.progress || {}
      return `抓正文 ${p.done || 0}/${p.total || 0}`
    }
    if (aiPending.value > 0) return `AI 分析中 · 队列 ${aiPending.value}`
    return ''
  })

  /** 侧栏源健康红点：需要用户操作或状态异常时为 true。 */
  const sourceAlert = computed(() => {
    const d = scheduler.value
    return Boolean(d?.last_skip_reason) && needsLogin.value
  })

  // -------------------------------------------------------------------
  // 拉取
  // -------------------------------------------------------------------
  async function refresh() {
    // 各接口互不依赖，并行拉；任何一个失败都不该拖垮其余的，
    // 所以用 allSettled 而不是 all。
    const results = await Promise.allSettled([
      api.getAuthStatus(),
      api.getSyncStatus(),
      api.getContentStatus(),
      getAiStatus(),
      api.getSchedulerStatus(),
      api.getHealth(),
    ])

    const [a, s, c, i, sch, h] = results
    if (a.status === 'fulfilled') {
      auth.value = a.value
      login.value = a.value.login || login.value
    }
    if (s.status === 'fulfilled') sync.value = s.value
    if (c.status === 'fulfilled') content.value = c.value
    if (i.status === 'fulfilled') ai.value = i.value
    if (sch.status === 'fulfilled') scheduler.value = sch.value
    if (h.status === 'fulfilled') health.value = h.value

    // 数据版本变了 → 通知列表该重新拉了。
    // revision 覆盖总数 / AI 完成数 / 正文数三者（见后端 data_revision）。
    const revision = health.value?.database?.revision
    if (revision) {
      if (lastRevision !== null && revision !== lastRevision) {
        taskEpoch.value += 1
      }
      lastRevision = revision
    }

    const failure = results.find((r) => r.status === 'rejected')
    lastError.value = failure ? failure.reason.message : ''
  }

  /**
   * 启动轮询。
   *
   * 间隔自适应：忙碌时 4 秒（看得见进度），空闲时 30 秒。
   * 不用 SSE 的原因见 backend/api/auth.py：登录可能持续几分钟，
   * 中间没有频繁的状态变化，轮询更简单也更可靠
   * （页面刷新后仍能立刻拿到当前状态）。
   */
  function startPolling() {
    stopPolling()
    const tick = async () => {
      await refresh()
      timer = setTimeout(tick, busy.value ? 4000 : 30000)
    }
    tick()
  }

  function stopPolling() {
    if (timer) {
      clearTimeout(timer)
      timer = null
    }
    stopLoginPolling()
  }

  /** 登录期间 1 秒一次 —— 用户正盯着看，必须立刻有反馈。 */
  function startLoginPolling() {
    stopLoginPolling()
    const tick = async () => {
      try {
        login.value = await api.getLoginProgress()
        auth.value = { ...auth.value, auth_state: login.value.auth_state }
      } catch {
        /* 单次失败忽略，下一拍重试 */
      }
      if (login.value.active) {
        loginTimer = setTimeout(tick, 1000)
      } else {
        loginTimer = null
        // 登录结束 → 立刻同步一次全量状态，让界面尽快反映结果
        await refresh()
        taskEpoch.value += 1
      }
    }
    tick()
  }

  function stopLoginPolling() {
    if (loginTimer) {
      clearTimeout(loginTimer)
      loginTimer = null
    }
  }

  // -------------------------------------------------------------------
  // 动作
  // -------------------------------------------------------------------
  /** 用户点"先看看已缓存的通知" —— 关掉引导页，但下次失效会再弹。 */
  function dismissLoginGate() {
    loginGateDismissed.value = true
  }

  /** 用户主动点"去登录" —— 重新打开引导页。 */
  function reopenLoginGate() {
    loginGateDismissed.value = false
  }

  async function startLogin() {
    const res = await api.startLogin()
    login.value = res.login || { active: true, phase: 'waiting' }
    startLoginPolling()
    return res
  }

  async function cancelLogin() {
    const res = await api.cancelLogin()
    login.value = res
    stopLoginPolling()
    await refresh()
    return res
  }

  /** 用户说"我登录好了" → 复检一次。 */
  async function recheckAuth() {
    const res = await api.recheckAuth()
    if (res.auth_state === 'ok') loginGateDismissed.value = false
    await refresh()
    return res
  }

  async function restoreWindow() {
    return api.restoreWindow()
  }

  /** 手动触发同步。立即返回，进度靠轮询。 */
  async function syncNow(maxPages = null) {
    const res = await api.syncAll(maxPages)
    await refresh()
    return res
  }

  async function fetchContent(budget = null) {
    const res = await api.fetchContent(budget)
    await refresh()
    return res
  }

  async function runNow() {
    const res = await api.runSchedulerNow()
    await refresh()
    taskEpoch.value += 1
    return res
  }

  async function setInterval_(minutes) {
    const res = await api.setSyncInterval(minutes)
    await refresh()
    return res
  }

  async function checkForUpdates({ force = false, auto = false, repo = '' } = {}) {
    if (updateChecking.value) return updateInfo.value
    updateChecking.value = true
    try {
      const res = await api.checkAppUpdate({ force, auto, repo })
      updateInfo.value = res
      if (res?.has_update && res?.latest_version) {
        const seenKey = `dismissed_update_${res.latest_version}`
        if (auto && sessionStorage.getItem(seenKey)) {
          updateDismissed.value = true
        } else if (force) {
          updateDismissed.value = false
          sessionStorage.removeItem(seenKey)
        }
      }
      return res
    } catch {
      return null
    } finally {
      updateChecking.value = false
    }
  }

  function dismissUpdate() {
    updateDismissed.value = true
    const ver = updateInfo.value?.latest_version
    if (ver) sessionStorage.setItem(`dismissed_update_${ver}`, '1')
  }

  return {
    // 状态
    auth,
    sync,
    content,
    ai,
    scheduler,
    health,
    login,
    lastError,
    updateInfo,
    updateChecking,
    updateDismissed,
    taskEpoch,
    loginGateDismissed,
    // 派生
    authState,
    needsLogin,
    wafBlocked,
    syncRunning,
    contentRunning,
    aiQueue,
    aiPending,
    llmConfigured,
    noticeTotal,
    busy,
    activityText,
    sourceAlert,
    // 动作
    refresh,
    startPolling,
    stopPolling,
    dismissLoginGate,
    reopenLoginGate,
    startLogin,
    cancelLogin,
    restoreWindow,
    recheckAuth,
    syncNow,
    fetchContent,
    runNow,
    setInterval_,
    checkForUpdates,
    dismissUpdate,
  }
})
