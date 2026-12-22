<script setup>
import { computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { useCapturesStore } from '@/stores/captures'
import { useNoticesStore, VIEW_ALL, VIEW_DUE, VIEW_STARRED, VIEW_UNREAD } from '@/stores/notices'
import { useSourcesStore } from '@/stores/sources'
import { useSystemStore } from '@/stores/system'
import { categoryStyle, sortCategories } from '@/utils/category'
import { healthShort, healthStyle } from '@/utils/health'

defineProps({
  active: { type: String, default: 'inbox' },
})

const router = useRouter()
const captures = useCapturesStore()
const notices = useNoticesStore()
const sources = useSourcesStore()
const system = useSystemStore()

function goLogin() {
  system.reopenLoginGate()
  router.push({ name: 'login' })
}

const INBOX_VIEWS = [
  { key: VIEW_ALL, label: '全部通知' },
  { key: VIEW_UNREAD, label: '未读' },
  { key: VIEW_STARRED, label: '星标收藏' },
  { key: VIEW_DUE, label: '即将截止' },
]

const categories = computed(() => sortCategories(notices.stats.by_category || []))

const counts = computed(() => ({
  [VIEW_ALL]: notices.stats.total || 0,
  [VIEW_UNREAD]: notices.stats.unread || 0,
  [VIEW_STARRED]: notices.stats.starred || 0,
  [VIEW_DUE]: notices.stats.due_soon || 0,
}))

const enabledSources = computed(() => sources.items.filter((s) => s.enabled))
const anySourceAlert = computed(() =>
  sources.items.some((s) => s.needs_user_action || s.health_status === 'failed')
)

function pickView(key) {
  router.push({ name: 'inbox' })
  notices.setView(key)
}

function pickCategory(cat) {
  router.push({ name: 'inbox' })
  notices.setCategory(cat)
}

onMounted(() => {
  sources.load()
  notices.loadStats()
  captures.refreshStatus()
})
</script>

<template>
  <aside
    class="flex w-[224px] flex-none flex-col overflow-y-auto border-r border-line
           bg-surface px-3 py-4"
  >
    <!-- 工作台：信息截取 & 日历 -->
    <div class="mb-5">
      <div class="section-title">工作台</div>
      <div
        class="nav-item"
        :class="active === 'captures' && 'on'"
        @click="router.push({ name: 'captures' })"
      >
        <svg class="h-4 w-4 flex-none" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="6" cy="6" r="3" />
          <circle cx="6" cy="18" r="3" />
          <line x1="20" y1="4" x2="8.12" y2="15.88" />
          <line x1="14.47" y1="14.48" x2="20" y2="20" />
          <line x1="8.12" y1="8.12" x2="12" y2="12" />
        </svg>
        <span>待分配任务</span>
        <span
          v-if="captures.pendingCount > 0"
          class="tnum ml-auto rounded-full bg-accent px-1.5 py-px text-[11px] font-semibold text-white"
        >
          {{ captures.pendingCount }}
        </span>
      </div>

      <div
        class="nav-item"
        :class="active === 'calendar' && 'on'"
        @click="router.push({ name: 'calendar' })"
      >
        <svg class="h-4 w-4 flex-none" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <rect x="3" y="4" width="18" height="18" rx="2" />
          <line x1="16" y1="2" x2="16" y2="6" />
          <line x1="8" y1="2" x2="8" y2="6" />
          <line x1="3" y1="10" x2="21" y2="10" />
        </svg>
        <span>日历日程</span>
      </div>
    </div>

    <!-- 收件箱 -->
    <div class="mb-5">
      <div class="section-title">公文通收件箱</div>
      <div
        v-for="v in INBOX_VIEWS"
        :key="v.key"
        class="nav-item"
        :class="active === 'inbox' && notices.view === v.key && !notices.category && 'on'"
        @click="pickView(v.key)"
      >
        <svg v-if="v.key === VIEW_ALL" class="h-4 w-4 flex-none" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <polyline points="22 12 16 12 14 15 10 15 8 12 2 12" />
          <path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z" />
        </svg>
        <svg v-else-if="v.key === VIEW_UNREAD" class="h-4 w-4 flex-none" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="4" />
        </svg>
        <svg v-else-if="v.key === VIEW_STARRED" class="h-4 w-4 flex-none" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" />
        </svg>
        <svg v-else class="h-4 w-4 flex-none" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="10" />
          <polyline points="12 6 12 12 16 14" />
        </svg>
        <span>{{ v.label }}</span>
        <span class="tnum ml-auto text-[11.5px] text-ink-3">
          {{ counts[v.key] }}
        </span>
      </div>
    </div>

    <!-- 分类 -->
    <div v-if="categories.length" class="mb-5">
      <div class="section-title">分类</div>
      <div
        v-for="c in categories"
        :key="c.category"
        class="nav-item"
        :class="active === 'inbox' && notices.category === c.category && 'on'"
        @click="pickCategory(c.category)"
      >
        <span class="h-[7px] w-[7px] flex-none rounded-full" :class="categoryStyle(c.category).dot" />
        <span class="truncate">{{ c.category }}</span>
        <span class="tnum ml-auto text-[11.5px] text-ink-3">{{ c.count }}</span>
      </div>
    </div>

    <!-- 信息源健康 -->
    <div class="mb-4">
      <div class="flex items-center justify-between pr-2">
        <div class="section-title">信息源</div>
        <button
          class="pb-1.5 text-[11px] text-ink-3 hover:text-accent"
          title="查看健康看板"
          @click="router.push({ name: 'health' })"
        >
          看板
        </button>
      </div>

      <div v-if="!enabledSources.length" class="px-2 text-[12px] text-ink-3">
        还没有信息源
      </div>

      <div
        v-for="s in enabledSources"
        :key="s.id"
        class="nav-item"
        :class="active === 'health' && 'on'"
        @click="router.push({ name: 'health' })"
      >
        <span class="h-[7px] w-[7px] flex-none rounded-full" :class="healthStyle(s.health_status).dot" />
        <span class="truncate">{{ s.name }}</span>
        <span class="ml-auto text-[11.5px]" :class="healthStyle(s.health_status).text">
          {{ healthShort(s.health_status) }}
        </span>
      </div>

      <button
        v-if="anySourceAlert"
        class="mt-2 w-full rounded-lg border border-urgent/20 bg-urgent-soft px-2.5 py-1.5 text-left
               text-[11.5px] leading-snug text-urgent transition hover:opacity-90"
        @click="goLogin"
      >
        需要登录认证 · 点此前往
      </button>
    </div>

    <!-- 底部工具入口 -->
    <div class="mt-auto space-y-0.5 border-t border-line pt-3">
      <div
        class="nav-item"
        :class="active === 'review' && 'on'"
        @click="router.push({ name: 'review' })"
      >
        <svg class="h-4 w-4 flex-none" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z" />
          <line x1="7" y1="7" x2="7.01" y2="7" />
        </svg>
        <span>人工标注</span>
      </div>
      <div
        class="nav-item"
        :class="active === 'sources' && 'on'"
        @click="router.push({ name: 'sources' })"
      >
        <svg class="h-4 w-4 flex-none" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <ellipse cx="12" cy="5" rx="9" ry="3" />
          <path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3" />
          <path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5" />
        </svg>
        <span>信息源管理</span>
      </div>
      <div
        class="nav-item"
        :class="active === 'import' && 'on'"
        @click="router.push({ name: 'import' })"
      >
        <svg class="h-4 w-4 flex-none" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2" />
          <rect x="8" y="2" width="8" height="4" rx="1" />
        </svg>
        <span>手动粘贴导入</span>
      </div>
      <div
        class="nav-item"
        :class="active === 'settings' && 'on'"
        @click="router.push({ name: 'settings' })"
      >
        <svg class="h-4 w-4 flex-none" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="3" />
          <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
        </svg>
        <span>设置</span>
      </div>
    </div>
  </aside>
</template>
