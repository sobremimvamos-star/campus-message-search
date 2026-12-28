<script setup>
/**
 * 网页级物理滑动导航顶栏 —— 带平滑测距滑动胶囊滑块 + Ctrl+K 唤起 + 截取状态脉冲。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import SyncIndicator from './SyncIndicator.vue'
import { useCapturesStore } from '@/stores/captures'
import { useNoticesStore } from '@/stores/notices'
import { useSettingsStore, VISUAL_PRESETS } from '@/stores/settings'
import { useSourcesStore } from '@/stores/sources'
import { useSystemStore } from '@/stores/system'
import { useUiStore } from '@/stores/ui'

const props = defineProps({
  active: { type: String, default: 'inbox' },
})
const emit = defineEmits(['open-palette', 'open-onboarding'])

const router = useRouter()
const captures = useCapturesStore()
const notices = useNoticesStore()
const settings = useSettingsStore()
const sources = useSourcesStore()
const system = useSystemStore()
const ui = useUiStore()

const syncing = ref(false)
const toolsOpen = ref(false)
const toolsMenuRef = ref(null)
const vibeOpen = ref(false)
const vibeMenuRef = ref(null)

// 物理滑动药丸测距
const navWrap = ref(null)
const tabEls = ref({})
const sliderStyle = ref({ left: '0px', width: '0px', opacity: 0 })

const MAIN_TABS = computed(() => [
  { key: 'inbox', label: '智能收件箱', badge: notices.stats.unread || 0 },
  { key: 'captures', label: '信息截取池', badge: captures.pendingCount || 0 },
  { key: 'calendar', label: '日历日程', badge: 0 },
])

function updateSlider() {
  nextTick(() => {
    const el = tabEls.value[props.active]
    const wrap = navWrap.value
    if (!el || !wrap) {
      sliderStyle.value = { ...sliderStyle.value, opacity: 0 }
      return
    }
    sliderStyle.value = {
      left: `${el.offsetLeft}px`,
      width: `${el.offsetWidth}px`,
      opacity: 1,
    }
  })
}

watch(
  () => [props.active, notices.stats.unread, captures.pendingCount],
  () => updateSlider(),
  { immediate: true }
)

const THEMES = [
  { key: 'auto', label: '跟随系统' },
  { key: 'light', label: '浅色' },
  { key: 'dark', label: '深色' },
]

const showLoginHint = computed(
  () => system.authState === 'login_required' || system.authState === 'waf_blocked'
)
const anySourceAlert = computed(() =>
  sources.items.some((s) => s.needs_user_action || s.health_status === 'failed')
)
const isToolRoute = computed(() =>
  ['health', 'sources', 'import', 'review', 'settings'].includes(String(router.currentRoute.value.name))
)

function goLogin() {
  toolsOpen.value = false
  system.reopenLoginGate()
  router.push({ name: 'login' })
}

function go(name) {
  toolsOpen.value = false
  router.push({ name })
}

async function toggleCapture(e) {
  try {
    const snap = await captures.setEnabled(!captures.enabled)
    if (snap.enabled && e?.clientX) {
      window.dispatchEvent(new CustomEvent('campus:burst', { detail: { x: e.clientX, y: e.clientY } }))
    }
    ui.info(snap.message || (snap.enabled ? '已开启信息截取' : '已关闭信息截取'))
  } catch (e) {
    ui.error(`切换失败：${e.message}`)
  }
}

async function syncNow() {
  if (syncing.value) return
  syncing.value = true
  try {
    const res = await system.syncNow()
    if (res.status === 'busy') {
      ui.info('已有同步任务在运行')
    } else if (res.status === 'login_required') {
      ui.warn('登录状态已失效，请先登录')
      goLogin()
    } else {
      ui.success('同步已开始')
    }
  } catch (e) {
    ui.error(`同步失败：${e.message}`)
  } finally {
    syncing.value = false
  }
}

function choosePreset(preset) {
  settings.setVisualPreset(preset.key)
  vibeOpen.value = false
  window.dispatchEvent(new CustomEvent('campus:burst'))
  ui.info(`已切换视觉氛围：${preset.label}`)
}

function handleOutsideClick(e) {
  if (toolsOpen.value && toolsMenuRef.value && !toolsMenuRef.value.contains(e.target)) {
    toolsOpen.value = false
  }
  if (vibeOpen.value && vibeMenuRef.value && !vibeMenuRef.value.contains(e.target)) {
    vibeOpen.value = false
  }
}

onMounted(() => {
  sources.load()
  notices.loadStats()
  captures.refreshStatus()
  updateSlider()
  window.addEventListener('resize', updateSlider)
  document.addEventListener('click', handleOutsideClick)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', updateSlider)
  document.removeEventListener('click', handleOutsideClick)
})
</script>

<template>
  <header class="z-30 flex flex-none items-center justify-between gap-3 px-6 pb-2 pt-3.5">
    <!-- 左：品牌标志 -->
    <button
      class="group flex items-center gap-2.5 rounded-xl px-1.5 py-1 transition hover:opacity-90"
      @click="go('inbox')"
    >
      <span
        class="flex h-8 w-8 items-center justify-center rounded-xl bg-gradient-to-br from-accent via-[#3b82f6] to-[#06b6d4] text-white shadow-[0_4px_12px_rgba(79,70,229,0.28)]"
      >
        <svg class="h-4 w-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
          <path d="M12 2L2 7l10 5 10-5-10-5z" />
          <path d="M2 17l10 5 10-5" />
          <path d="M2 12l10 5 10-5" />
        </svg>
      </span>
      <span class="hidden text-left leading-tight sm:block">
        <span class="block text-[14px] font-semibold tracking-tight text-ink">Campus Studio</span>
        <span class="block text-[10.5px] text-ink-3">校园通知与日程中枢</span>
      </span>
    </button>

    <!-- 中：物理滑动药丸导航 -->
    <nav class="glass-stage relative flex items-center gap-1 rounded-2xl p-1">
      <div ref="navWrap" class="relative flex items-center gap-0.5">
        <!-- 平滑滑动的高亮背板 -->
        <span
          class="pointer-events-none absolute inset-y-0 rounded-xl bg-gradient-to-r from-accent to-[#3b82f6] shadow-sm transition-all duration-300"
          :style="{
            left: sliderStyle.left,
            width: sliderStyle.width,
            opacity: sliderStyle.opacity,
            transitionTimingFunction: 'cubic-bezier(0.22, 1, 0.36, 1)',
          }"
        />

        <button
          v-for="tab in MAIN_TABS"
          :key="tab.key"
          :ref="(el) => { if (el) tabEls[tab.key] = el }"
          class="relative z-10 flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-[13px] font-medium transition-colors duration-200"
          :class="active === tab.key ? 'text-white' : 'text-ink-2 hover:text-ink'"
          @click="go(tab.key)"
        >
          <span>{{ tab.label }}</span>
          <span
            v-if="tab.badge > 0"
            class="tnum rounded-full px-1.5 py-px text-[10.5px] font-semibold"
            :class="
              active === tab.key
                ? 'bg-white/25 text-white'
                : 'bg-accent-soft text-accent-text'
            "
          >
            {{ tab.badge }}
          </span>
        </button>
      </div>

      <div ref="toolsMenuRef" class="relative z-10">
        <button
          class="flex items-center gap-1 rounded-xl px-3 py-1.5 text-[13px] font-medium transition-colors"
          :class="isToolRoute || toolsOpen ? 'bg-accent-soft text-accent-text' : 'text-ink-2 hover:text-ink'"
          @click.stop="toolsOpen = !toolsOpen"
        >
          <span>工具箱</span>
          <span v-if="anySourceAlert" class="h-1.5 w-1.5 rounded-full bg-urgent" />
          <svg
            class="h-3.5 w-3.5 transition-transform duration-200"
            :class="toolsOpen && 'rotate-180'"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
          >
            <polyline points="6 9 12 15 18 9" />
          </svg>
        </button>

        <transition name="pop">
          <div
            v-if="toolsOpen"
            class="glass-stage absolute right-0 top-[calc(100%+10px)] z-50 w-48 rounded-2xl p-1.5 shadow-drawer"
          >
            <button class="nav-item w-full justify-between" @click="go('health')">
              <span>源健康看板</span>
              <span v-if="anySourceAlert" class="h-2 w-2 rounded-full bg-urgent" />
            </button>
            <button class="nav-item w-full" @click="go('import')">手动粘贴导入</button>
            <button class="nav-item w-full" @click="go('sources')">信息源管理</button>
            <button class="nav-item w-full" @click="go('review')">人工标注评测</button>
            <div class="my-1 border-t border-line" />
            <button
              class="nav-item w-full"
              @click="toolsOpen = false; emit('open-onboarding')"
            >
              新手使用引导
            </button>
            <button class="nav-item w-full" @click="go('settings')">偏好与大模型设置</button>
          </div>
        </transition>
      </div>
    </nav>

    <!-- 右：指令搜索 + 截取雷达胶囊 + 主题 -->
    <div class="flex items-center gap-2">
      <div class="hidden xl:block">
        <SyncIndicator />
      </div>

      <button
        class="glass-stage hidden items-center gap-2 rounded-xl px-2.5 py-1.5 text-[12px] text-ink-3 transition hover:border-accent hover:text-ink lg:flex"
        title="快速指令与全局搜索 (Ctrl+K)"
        @click="emit('open-palette')"
      >
        <svg class="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="11" cy="11" r="8" />
          <line x1="21" y1="21" x2="16.65" y2="16.65" />
        </svg>
        <span>指令</span>
        <span class="kbd">Ctrl K</span>
      </button>

      <button
        class="relative flex items-center gap-2 rounded-xl border px-3 py-1.5 text-[12px] font-medium transition-all active:scale-[0.97]"
        :class="
          captures.enabled
            ? 'border-cat-green bg-cat-green-soft text-cat-green shadow-sm'
            : 'border-line-2 bg-surface text-ink-2 hover:border-accent hover:text-ink'
        "
        title="开启/关闭全局截取（也可在托盘右键控制）"
        @click="toggleCapture"
      >
        <span class="relative flex h-2 w-2 items-center justify-center">
          <span
            v-if="captures.enabled"
            class="absolute inline-flex h-full w-full animate-ping rounded-full bg-cat-green opacity-75"
          />
          <span
            class="relative inline-flex h-2 w-2 rounded-full"
            :class="captures.enabled ? 'bg-cat-green' : 'bg-ink-3'"
          />
        </span>
        <span>{{ captures.enabled ? '截取中' : '信息截取' }}</span>
      </button>

      <button
        class="glass-stage flex h-8 w-8 items-center justify-center rounded-xl text-ink-2 transition hover:text-ink"
        title="立即同步公文通"
        :disabled="syncing"
        @click="syncNow"
      >
        <svg
          class="h-3.5 w-3.5"
          :class="syncing && 'animate-spin'"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
        >
          <path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" />
          <path d="M3 3v5h5" />
          <path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16" />
          <path d="M16 16h5v5" />
        </svg>
      </button>

      <button
        v-if="showLoginHint"
        class="btn-primary !py-1.5 !text-[12px]"
        @click="goLogin"
      >
        连接校网
      </button>

      <!-- 视觉流光氛围预设切换 -->
      <div ref="vibeMenuRef" class="relative">
        <button
          class="glass-stage flex h-8 items-center gap-1.5 rounded-xl px-2.5 text-[12px] text-ink-2 transition hover:border-accent hover:text-ink"
          :class="vibeOpen && 'border-accent text-accent-text'"
          title="切换动态粒子与极光背景氛围"
          @click.stop="vibeOpen = !vibeOpen"
        >
          <svg class="h-3.5 w-3.5 text-[#22d3ee]" viewBox="0 0 24 24" fill="currentColor">
            <path d="M12 2l1.8 6.2L20 10l-6.2 1.8L12 18l-1.8-6.2L4 10l6.2-1.8L12 2z" />
          </svg>
          <span class="hidden sm:inline">氛围</span>
        </button>

        <transition name="pop">
          <div
            v-if="vibeOpen"
            class="glass-stage absolute right-0 top-[calc(100%+10px)] z-50 w-56 rounded-2xl p-1.5 shadow-drawer"
          >
            <div class="px-2.5 pb-1 pt-1 text-[10.5px] font-semibold uppercase tracking-wider text-ink-3">
              背景粒子与视觉氛围
            </div>
            <button
              v-for="p in VISUAL_PRESETS"
              :key="p.key"
              class="nav-item w-full flex-col items-start gap-0.5 py-2"
              :class="settings.visualPreset === p.key && 'on'"
              @click="choosePreset(p)"
            >
              <div class="flex w-full items-center justify-between">
                <span class="font-medium">{{ p.label }}</span>
                <span v-if="settings.visualPreset === p.key" class="h-1.5 w-1.5 rounded-full bg-accent" />
              </div>
              <span class="text-[10.5px] text-ink-3">{{ p.desc }}</span>
            </button>
          </div>
        </transition>
      </div>

      <div class="glass-stage flex gap-0.5 rounded-xl p-0.5">
        <button
          v-for="t in THEMES"
          :key="t.key"
          class="flex h-7 w-7 items-center justify-center rounded-lg transition"
          :class="
            settings.theme === t.key
              ? 'bg-accent text-white shadow-sm'
              : 'text-ink-3 hover:text-ink'
          "
          :title="t.label"
          @click="settings.setTheme(t.key)"
        >
          <svg v-if="t.key === 'auto'" class="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <rect x="2" y="3" width="20" height="14" rx="2" />
            <line x1="8" y1="21" x2="16" y2="21" />
            <line x1="12" y1="17" x2="12" y2="21" />
          </svg>
          <svg v-else-if="t.key === 'light'" class="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <circle cx="12" cy="12" r="4" />
            <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41" />
          </svg>
          <svg v-else class="h-3.5 w-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />
          </svg>
        </button>
      </div>
    </div>
  </header>
</template>

<style scoped>
.pop-enter-active,
.pop-leave-active {
  transition: opacity 150ms ease, transform 180ms cubic-bezier(0.22, 1, 0.36, 1);
}
.pop-enter-from,
.pop-leave-to {
  opacity: 0;
  transform: translateY(-6px) scale(0.96);
}
</style>
