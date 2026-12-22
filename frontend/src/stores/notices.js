import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import * as api from '@/api/notices'

/** 收件箱的三种视图（侧栏"收件箱"分组）。 */
export const VIEW_ALL = 'all'
export const VIEW_UNREAD = 'unread'
export const VIEW_STARRED = 'starred'
export const VIEW_DUE = 'due'

const PAGE_SIZE = 30

/**
 * 通知列表：筛选、搜索、分页、状态、详情。
 *
 * 列表用「加载更多」而不是页码 —— 这是信息流工具，
 * 用户的心智是"往下翻"而不是"跳到第 3 页"。
 */
export const useNoticesStore = defineStore('notices', () => {
  const items = ref([])
  const total = ref(0)
  const page = ref(1)
  const pages = ref(1)
  const loading = ref(false)
  const loadingMore = ref(false)
  const error = ref('')

  const stats = ref({
    total: 0,
    unread: 0,
    starred: 0,
    ai_pending: 0,
    ai_done: 0,
    due_soon: 0,
    by_category: [],
  })

  // ---- 筛选条件 ----
  const view = ref(VIEW_ALL)
  const category = ref(null)
  const search = ref('')
  const sort = ref('publish_date')
  const order = ref('desc')

  // ---- 详情抽屉 ----
  const current = ref(null)      // 列表里的那条（用于立即渲染骨架）
  const detail = ref(null)       // 含正文的完整数据
  const detailLoading = ref(false)
  const drawerOpen = ref(false)

  /** 是否处于"有筛选条件"的状态 —— 空列表时要区分"没有通知"和"筛没了"。 */
  const filtered = computed(
    () => Boolean(search.value || category.value || view.value !== VIEW_ALL)
  )

  const hasMore = computed(() => page.value < pages.value)

  function buildParams() {
    const params = {
      page: page.value,
      page_size: PAGE_SIZE,
      sort: sort.value,
      order: order.value,
      search: search.value.trim() || undefined,
      category: category.value || undefined,
    }

    if (view.value === VIEW_UNREAD) params.unread_only = true
    if (view.value === VIEW_STARRED) params.starred_only = true
    // 7 天窗口与 DESIGN.md 9.3 的"临近"阈值一致
    if (view.value === VIEW_DUE) params.deadline_within = 7

    return params
  }

  /** 首屏/筛选变化时重新加载。 */
  async function load() {
    loading.value = true
    error.value = ''
    page.value = 1
    try {
      const res = await api.listNotices(buildParams())
      items.value = res.items
      total.value = res.total
      pages.value = res.pages
    } catch (e) {
      error.value = e.message
      items.value = []
      total.value = 0
      pages.value = 1
    } finally {
      loading.value = false
    }
  }

  /** 加载下一页，追加到列表尾部。 */
  async function loadMore() {
    if (loadingMore.value || !hasMore.value) return
    loadingMore.value = true
    try {
      page.value += 1
      const res = await api.listNotices(buildParams())
      // 按 id 去重再追加：同步任务可能刚好插入了新通知，
      // 导致后一页出现与前一页重叠的记录
      const seen = new Set(items.value.map((n) => n.id))
      items.value = [...items.value, ...res.items.filter((n) => !seen.has(n.id))]
      total.value = res.total
      pages.value = res.pages
    } catch (e) {
      page.value -= 1
      error.value = e.message
    } finally {
      loadingMore.value = false
    }
  }

  /**
   * 保留已加载页数的刷新。
   *
   * =================================================================
   * 为什么不能直接调用 load()
   * =================================================================
   *
   * 后台任务完成会自动触发刷新（见 stores/system.js 的 taskEpoch）。
   * 而 load() 会重置到第 1 页 —— 用户翻了 5 页、正在读第 70 条，
   * 一次后台 AI 分析完成就把列表打回 30 条，浏览位置全丢。
   * AI 分析期间这个刷新每 30 秒发生一次，等于根本没法往下读。
   *
   * 所以刷新时带上"已经翻了多少页"，重新拉同样多页。
   * 只有筛选条件变化时才用 load() 真正重置。
   *
   * 页数而不是条数：新通知插入会让所有页整体后移，
   * 按页数重拉得到的就是"大约原来那么多条" —— 这正是想要的效果。
   */
  async function refresh() {
    const loadedPages = page.value

    // 只加载了一页（绝大多数情况）：和重置没区别，一次请求搞定
    if (loadedPages <= 1) return load()

    loadingMore.value = true
    try {
      const results = await Promise.all(
        Array.from({ length: loadedPages }, (_, i) =>
          api.listNotices({ ...buildParams(), page: i + 1 })
        )
      )

      // 并发拉取期间可能有新通知插入，导致页与页之间出现重叠 ——
      // 按 id 去重后再拼接
      const seen = new Set()
      const merged = []
      for (const res of results) {
        for (const n of res.items) {
          if (seen.has(n.id)) continue
          seen.add(n.id)
          merged.push(n)
        }
      }

      items.value = merged
      total.value = results[0].total
      pages.value = results[0].pages
    } catch (e) {
      error.value = e.message
    } finally {
      loadingMore.value = false
    }
  }

  async function loadStats() {
    try {
      stats.value = await api.getStats()
    } catch {
      /* 统计失败不影响主列表 */
    }
  }

  /** 筛选条件变化 → 重载。搜索走防抖，见 SearchBar 组件。 */
  async function applyFilters() {
    await Promise.all([load(), loadStats()])
  }

  function setView(v) {
    view.value = v
    category.value = null
    return applyFilters()
  }

  function setCategory(c) {
    category.value = category.value === c ? null : c
    if (category.value) view.value = VIEW_ALL
    return applyFilters()
  }

  function setSearch(q) {
    search.value = q
    return applyFilters()
  }

  function setSort(value) {
    // 截止时间用升序（最近的先），其余用降序（最新的先）
    if (value === 'deadline') {
      sort.value = 'deadline'
      order.value = 'asc'
    } else {
      sort.value = 'publish_date'
      order.value = 'desc'
    }
    return applyFilters()
  }

  // -------------------------------------------------------------------
  // 详情
  // -------------------------------------------------------------------
  async function open(notice) {
    current.value = notice
    detail.value = null
    drawerOpen.value = true
    detailLoading.value = true
    try {
      detail.value = await api.getNotice(notice.id)
      // 打开即已读 —— 这是收件箱的通用预期
      if (notice.user_status === 'unread') await markRead(notice.id)
    } catch (e) {
      error.value = e.message
    } finally {
      detailLoading.value = false
    }
  }

  function close() {
    drawerOpen.value = false
    current.value = null
    detail.value = null
  }

  /**
   * 抽屉开着时重新拉一次详情。
   *
   * 为什么需要：详情是一份快照。用户点开一条还在分析中的通知、
   * 就这么看着，AI 结果到达时抽屉不会自己更新 ——
   * 得关掉再打开才行。
   *
   * 只在抽屉开着时才发请求，不是每轮轮询都拉。
   * 正文抓取完也走这条路（content_fetched 由 false 变 true）。
   */
  async function refreshOpenDetail() {
    const id = current.value?.id
    if (!drawerOpen.value || !id) return

    try {
      const fresh = await api.getNotice(id)
      detail.value = fresh
    } catch {
      /* 单次失败忽略，下一轮还会试 */
    }
  }

  // -------------------------------------------------------------------
  // 状态
  // -------------------------------------------------------------------
  function patchLocal(id, changes) {
    const idx = items.value.findIndex((n) => n.id === id)
    if (idx >= 0) items.value[idx] = { ...items.value[idx], ...changes }
    if (current.value?.id === id) current.value = { ...current.value, ...changes }
    if (detail.value?.id === id) detail.value = { ...detail.value, ...changes }
  }

  async function markRead(id) {
    patchLocal(id, { user_status: 'read' })
    stats.value.unread = Math.max(0, (stats.value.unread || 0) - 1)
    try {
      await api.setStatus(id, 'read')
    } catch (e) {
      error.value = e.message
    }
  }

  async function setStatus(id, status) {
    const before = items.value.find((n) => n.id === id)?.user_status
    patchLocal(id, { user_status: status })
    try {
      await api.setStatus(id, status)
      await loadStats()
    } catch (e) {
      error.value = e.message
      if (before) patchLocal(id, { user_status: before })
    }
  }

  async function toggleStar(id) {
    const cur = items.value.find((n) => n.id === id) || current.value
    const next = cur?.user_status === 'starred' ? 'read' : 'starred'
    return setStatus(id, next)
  }

  /** 详情里修正分类后，把结果同步回列表。 */
  function applyCategoryFix(id, category) {
    patchLocal(id, { ai_category: category, ai_status: 'done' })
    loadStats()
  }

  /** 正文抓取完成后刷新详情。 */
  function applyContentFetched(id, contentText) {
    patchLocal(id, { content_fetched: true })
    if (detail.value?.id === id) {
      detail.value = { ...detail.value, content_fetched: true, content_text: contentText }
    }
  }

  return {
    // 状态
    items,
    total,
    page,
    pages,
    loading,
    loadingMore,
    error,
    stats,
    view,
    category,
    search,
    sort,
    order,
    current,
    detail,
    detailLoading,
    drawerOpen,
    // 派生
    filtered,
    hasMore,
    // 动作
    load,
    loadMore,
    refresh,
    loadStats,
    applyFilters,
    setView,
    setCategory,
    setSearch,
    setSort,
    open,
    close,
    refreshOpenDetail,
    markRead,
    setStatus,
    toggleStar,
    applyCategoryFix,
    applyContentFetched,
  }
})
