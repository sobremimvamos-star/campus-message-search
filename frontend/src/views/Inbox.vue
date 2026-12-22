<script setup>
/**
 * 网页级通知中枢 —— 顶部 3 卡片 Spotlight Bento Showcase + 浮动过滤条 + 通知流。
 */
import { computed, onMounted, watch } from 'vue'
import { useRouter } from 'vue-router'
import NoticeList from '@/components/NoticeList.vue'
import SearchBar from '@/components/SearchBar.vue'
import SpotlightCard from '@/components/SpotlightCard.vue'
import { localDateStr, localMonthStr, useCalendarStore } from '@/stores/calendar'
import { useCapturesStore } from '@/stores/captures'
import {
  useNoticesStore,
  VIEW_ALL,
  VIEW_DUE,
  VIEW_STARRED,
  VIEW_UNREAD,
} from '@/stores/notices'
import { useSystemStore } from '@/stores/system'
import { useUiStore } from '@/stores/ui'
import { categoryStyle, sortCategories } from '@/utils/category'
import { relativeDate } from '@/utils/datetime'

const router = useRouter()
const calendar = useCalendarStore()
const captures = useCapturesStore()
const notices = useNoticesStore()
const system = useSystemStore()
const ui = useUiStore()

const todayStr = localDateStr()

function goLogin() {
  system.reopenLoginGate()
  router.push({ name: 'login' })
}

const TABS = [
  { key: VIEW_ALL, label: '全部' },
  { key: VIEW_UNREAD, label: '未读' },
  { key: VIEW_STARRED, label: '星标' },
  { key: VIEW_DUE, label: '即将截止' },
]

const SORTS = [
  { key: 'publish_date', label: '最新发布' },
  { key: 'deadline', label: '即将截止' },
]

const categories = computed(() => sortCategories(notices.stats.by_category || []))

// 计算阅读完成度圆环比例
const readProgress = computed(() => {
  const total = notices.stats.total || 0
  const unread = notices.stats.unread || 0
  if (!total) return 0
  return Math.max(0, Math.min(100, Math.round(((total - unread) / total) * 100)))
})

const ringOffset = computed(() => {
  const circumference = 2 * Math.PI * 26
  return circumference * (1 - readProgress.value / 100)
})

// 近期即将截止（合并展示公文通 + 当月日历任务预览）
const urgentDeadlines = computed(() => {
  return [...(calendar.portalNotices || [])]
    .filter((n) => n.ai_deadline && n.ai_deadline >= todayStr)
    .slice(0, 3)
})

const todayCalendarTasks = computed(() =>
  (calendar.tasks || []).filter((t) => t.task_date === todayStr && t.status !== 'done')
)

function clearFilters() {
  notices.search = ''
  notices.category = null
  notices.view = VIEW_ALL
  notices.applyFilters()
}

async function quickToggleCapture(e) {
  try {
    const snap = await captures.setEnabled(!captures.enabled)
    if (snap.enabled && e?.clientX) {
      window.dispatchEvent(new CustomEvent('campus:burst', { detail: { x: e.clientX, y: e.clientY } }))
    }
    ui.info(snap.message || (snap.enabled ? '已开启信息截取' : '已关闭信息截取'))
  } catch (e) {
    ui.error(e.message)
  }
}

onMounted(() => {
  notices.applyFilters()
  notices.loadStats()
  calendar.loadMonth(localMonthStr())
  captures.refreshStatus()
})

watch(
  () => system.taskEpoch,
  () => {
    notices.refresh()
    notices.loadStats()
    notices.refreshOpenDetail()
  }
)
</script>

<template>
  <div class="flex min-h-0 flex-1 flex-col">
    <div class="min-h-0 flex-1 overflow-y-auto px-6 pb-10 pt-3">
      <div class="mx-auto flex w-full max-w-6xl flex-col gap-5">
        <!-- 网页级 3 卡片 Spotlight Bento Showcase -->
        <section class="grid grid-cols-1 gap-4 lg:grid-cols-12">
          <!-- Hero 左卡 (5列)：品牌叙事 + SVG 霓虹渐变圆环 + 状态胶囊 -->
          <SpotlightCard prism class="rounded-[24px] p-5 lg:col-span-5">
            <div class="flex h-full items-center justify-between gap-4">
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="chip gap-1.5 bg-accent-soft text-[11px] font-semibold uppercase tracking-wider text-accent-text">
                    <span class="h-1.5 w-1.5 animate-pulse rounded-full bg-[#22d3ee]" />
                    SZTU STUDIO
                  </span>
                  <button
                    v-if="system.needsLogin || system.wafBlocked"
                    class="chip cursor-pointer bg-cat-amber-soft text-cat-amber transition hover:brightness-95"
                    @click="goLogin"
                  >
                    ● 未连接校网 · 点此登录
                  </button>
                  <button
                    v-if="!system.llmConfigured"
                    class="chip cursor-pointer bg-surface-3 text-ink-2 transition hover:text-ink"
                    @click="router.push({ name: 'settings' })"
                  >
                    规则引擎 · 点此配 Key
                  </button>
                </div>

                <h1 class="display-title mt-3 text-[21px] font-bold leading-tight text-ink">
                  校园公文通与任务中枢
                </h1>
                <p class="mt-1.5 text-[12.5px] text-ink-2">
                  共缓存 <strong class="tnum text-ink">{{ notices.stats.total || 0 }}</strong> 条通知，
                  还有 <strong class="tnum text-accent-text">{{ notices.stats.unread || 0 }}</strong> 条待阅，
                  <strong class="tnum text-cat-amber">{{ notices.stats.due_soon || 0 }}</strong> 条 7 天内截止
                </p>
              </div>

              <!-- SVG 全息渐变环形进度指示器 -->
              <div class="relative flex h-[74px] w-[74px] flex-none items-center justify-center">
                <div class="pointer-events-none absolute inset-1 rounded-full bg-[#6366f1]/15 blur-md" />
                <svg class="relative h-full w-full -rotate-90 drop-shadow-[0_0_8px_rgba(99,102,241,0.35)]" viewBox="0 0 64 64">
                  <defs>
                    <linearGradient id="heroRingGrad" x1="0%" y1="0%" x2="100%" y2="100%">
                      <stop offset="0%" stop-color="#818cf8" />
                      <stop offset="55%" stop-color="#22d3ee" />
                      <stop offset="100%" stop-color="#c084fc" />
                    </linearGradient>
                  </defs>
                  <circle
                    cx="32"
                    cy="32"
                    r="26"
                    fill="none"
                    stroke="var(--border2)"
                    stroke-width="5.5"
                  />
                  <circle
                    cx="32"
                    cy="32"
                    r="26"
                    fill="none"
                    stroke="url(#heroRingGrad)"
                    stroke-width="5.5"
                    stroke-linecap="round"
                    :stroke-dasharray="2 * Math.PI * 26"
                    :stroke-dashoffset="ringOffset"
                    class="transition-all duration-700"
                  />
                </svg>
                <div class="absolute inset-0 flex flex-col items-center justify-center">
                  <span class="tnum text-[14.5px] font-bold text-ink">{{ readProgress }}%</span>
                  <span class="text-[9.5px] text-ink-3">已读</span>
                </div>
              </div>
            </div>
          </SpotlightCard>

          <!-- Hero 中卡 (4列)：近期 DDL 实时聚焦 -->
          <SpotlightCard class="rounded-[24px] p-5 lg:col-span-4">
            <div class="flex items-center justify-between">
              <span class="text-[12px] font-semibold text-ink-2">近期紧迫截止</span>
              <button
                class="text-[11.5px] font-medium text-accent-text hover:underline"
                @click="router.push({ name: 'calendar' })"
              >
                打开日历 →
              </button>
            </div>

            <div v-if="urgentDeadlines.length" class="mt-3 space-y-2">
              <button
                v-for="u in urgentDeadlines"
                :key="u.id"
                class="flex w-full items-center gap-2.5 rounded-xl bg-surface-2 px-3 py-1.5 text-left transition hover:bg-surface-3"
                @click="notices.open(u.id)"
              >
                <span class="chip !bg-urgent-soft !px-2 !py-0.5 !text-[10.5px] !text-urgent">
                  {{ relativeDate(u.ai_deadline) || u.ai_deadline.slice(5) }}
                </span>
                <span class="min-w-0 flex-1 truncate text-[12.5px] font-medium text-ink">
                  {{ u.title }}
                </span>
              </button>
            </div>

            <div v-else class="mt-4 flex flex-col items-start gap-2">
              <p class="text-[12.5px] text-ink-3">未来几天暂无紧迫的公文通截止项。</p>
              <button class="btn-ghost !py-1 !text-[12px]" @click="router.push({ name: 'import' })">
                手动导入公文通网页 →
              </button>
            </div>
          </SpotlightCard>

          <!-- Hero 右卡 (3列)：信息截取与今日日程直通 -->
          <SpotlightCard class="rounded-[24px] p-5 lg:col-span-3">
            <div class="flex items-center justify-between">
              <span class="text-[12px] font-semibold text-ink-2">跨软件捕获与待办</span>
              <span
                class="h-2 w-2 rounded-full"
                :class="captures.enabled ? 'animate-pulse bg-cat-green' : 'bg-ink-3'"
              />
            </div>

            <div class="mt-3 grid grid-cols-2 gap-2">
              <button
                class="rounded-2xl bg-surface-2 p-2.5 text-left transition hover:bg-surface-3"
                @click="router.push({ name: 'captures' })"
              >
                <div class="tnum text-[20px] font-bold leading-none text-ink">
                  {{ captures.pendingCount }}
                </div>
                <div class="mt-1 text-[11px] text-ink-3">待分配截取</div>
              </button>
              <button
                class="rounded-2xl bg-surface-2 p-2.5 text-left transition hover:bg-surface-3"
                @click="router.push({ name: 'calendar' })"
              >
                <div class="tnum text-[20px] font-bold leading-none text-accent-text">
                  {{ todayCalendarTasks.length }}
                </div>
                <div class="mt-1 text-[11px] text-ink-3">今日待办</div>
              </button>
            </div>

            <button
              class="mt-3 w-full rounded-xl py-1.5 text-[12px] font-medium transition"
              :class="
                captures.enabled
                  ? 'bg-cat-green-soft text-cat-green'
                  : 'bg-accent-soft text-accent-text hover:brightness-95'
              "
              @click="quickToggleCapture"
            >
              {{ captures.enabled ? '● 截取监听开启中（点击暂停）' : '▶ 一键开启微信信息截取' }}
            </button>
          </SpotlightCard>
        </section>

        <!-- 浮动玻璃筛选坞 -->
        <div class="glass-stage sticky top-2 z-20 flex flex-col gap-2.5 rounded-2xl p-3.5">
          <div class="flex flex-wrap items-center gap-2.5">
            <div class="min-w-[220px] flex-1">
              <SearchBar
                :model-value="notices.search"
                @update:model-value="notices.setSearch($event)"
              />
            </div>

            <div class="flex gap-1 rounded-xl bg-surface-2 p-1">
              <button
                v-for="t in TABS"
                :key="t.key"
                class="rounded-lg px-3 py-1 text-[12.5px] font-medium transition"
                :class="
                  notices.view === t.key && !notices.category
                    ? 'bg-accent text-white shadow-sm'
                    : 'text-ink-2 hover:text-ink'
                "
                @click="notices.setView(t.key)"
              >
                {{ t.label }}
              </button>
            </div>

            <select
              class="rounded-xl border border-line bg-surface-2 px-3 py-1.5 text-[12px] text-ink-2 outline-none focus:border-accent"
              :value="notices.sort"
              @change="notices.setSort($event.target.value)"
            >
              <option v-for="s in SORTS" :key="s.key" :value="s.key">
                按{{ s.label }}
              </option>
            </select>

            <span class="tnum px-1 text-[12px] text-ink-3">{{ notices.total }} 条</span>
          </div>

          <div v-if="categories.length" class="flex flex-wrap items-center gap-1.5">
            <button
              class="chip cursor-pointer transition"
              :class="
                !notices.category
                  ? 'bg-ink text-canvas'
                  : 'bg-surface-2 text-ink-2 hover:text-ink'
              "
              @click="notices.setView(notices.view)"
            >
              全部分类
            </button>
            <button
              v-for="c in categories"
              :key="c.category"
              class="chip cursor-pointer gap-1.5 transition"
              :class="
                notices.category === c.category
                  ? 'ring-2 ring-accent ' + categoryStyle(c.category).tag
                  : 'bg-surface-2 text-ink-2 hover:bg-surface-3'
              "
              @click="notices.setCategory(c.category)"
            >
              <span class="h-1.5 w-1.5 rounded-full" :class="categoryStyle(c.category).dot" />
              <span>{{ c.category }}</span>
              <span class="tnum opacity-65">{{ c.count }}</span>
            </button>
          </div>
        </div>

        <NoticeList
          :items="notices.items"
          :loading="notices.loading"
          :loading-more="notices.loadingMore"
          :has-more="notices.hasMore"
          :filtered="notices.filtered"
          :active-id="notices.current?.id ?? null"
          :error="notices.error"
          @open="notices.open($event)"
          @more="notices.loadMore()"
          @clear-filters="clearFilters"
          @login="goLogin"
          @import="router.push({ name: 'import' })"
        />
      </div>
    </div>
  </div>
</template>
