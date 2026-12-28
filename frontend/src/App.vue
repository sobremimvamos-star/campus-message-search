<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AmbientCanvas from '@/components/AmbientCanvas.vue'
import AssistantDock from '@/components/AssistantDock.vue'
import CommandPalette from '@/components/CommandPalette.vue'
import NoticeDetail from '@/components/NoticeDetail.vue'
import OnboardingModal from '@/components/OnboardingModal.vue'
import TopBar from '@/components/TopBar.vue'
import ToastHost from '@/components/ToastHost.vue'
import { getCalendarReminders } from '@/api/calendar'
import { useCapturesStore } from '@/stores/captures'
import { useSettingsStore } from '@/stores/settings'
import { useSystemStore } from '@/stores/system'
import { useUiStore } from '@/stores/ui'

const route = useRoute()
const router = useRouter()
const captures = useCapturesStore()
const system = useSystemStore()
const settings = useSettingsStore()
const ui = useUiStore()

const paletteOpen = ref(false)
const onboardingOpen = ref(false)
const activeSection = computed(() => String(route.name || 'inbox'))
const isLoginPage = computed(() => route.name === 'login')

async function initOnboarding() {
  await settings.load()
  const raw = String(settings.values.onboarding_done ?? '0').toLowerCase()
  if (!['1', 'true', 'yes', 'on'].includes(raw) && !settings.error) {
    onboardingOpen.value = true
  }
}

async function finishOnboarding() {
  onboardingOpen.value = false
  await settings.save({ onboarding_done: true })
}

async function finishAndGoSettings() {
  onboardingOpen.value = false
  system.dismissLoginGate()
  await settings.save({ onboarding_done: true })
  router.push({ name: 'settings' })
}

// 只有停留在需要校网的收件箱且未手动跳过时才自动去登录页；
// 在「信息截取池」「日历」等离线可用页面不强行跳走！
watch(
  () => system.needsLogin,
  (need) => {
    if (need && !system.loginGateDismissed && route.name === 'inbox') {
      router.push({ name: 'login' })
    }
  }
)

watch(
  () => system.authState,
  (state) => {
    if (state === 'ok') {
      system.reopenLoginGate()
      if (route.name === 'login') router.push({ name: 'inbox' })
    }
  }
)

function onGlobalKeydown(e) {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault()
    paletteOpen.value = !paletteOpen.value
  }
}

let stopThemeWatch = null
let reminderTimer = null
let updateTimer = null

const showUpdateBanner = computed(
  () => Boolean(system.updateInfo?.has_update) && !system.updateDismissed && !isLoginPage.value
)

async function checkUpcomingReminders() {
  try {
    const snap = await getCalendarReminders(1)
    if (!snap?.items?.length) return
    const urgent = snap.items.filter((x) => x.days_left === 0 || x.urgent_soon)
    const first = urgent[0] || snap.items[0]
    const seenKey = `reminded_${first.key}_${new Date().toISOString().slice(0, 10)}`
    if (sessionStorage.getItem(seenKey)) return
    sessionStorage.setItem(seenKey, '1')
    ui.warn(
      urgent.length
        ? `今日截止提醒：「${first.title}」（${first.due_label}）`
        : `明日截止提醒：「${first.title}」`
    )
  } catch {
    /* 静默忽略提醒轮询偶发失败 */
  }
}

onMounted(() => {
  settings.applyTheme(settings.theme)
  stopThemeWatch = settings.watchSystemTheme()
  initOnboarding()
  system.startPolling()
  captures.startWatchingPoll()
  checkUpcomingReminders()
  reminderTimer = setInterval(checkUpcomingReminders, 10 * 60 * 1000)
  updateTimer = setTimeout(() => {
    system.checkForUpdates({ auto: true })
  }, 2500)
  window.addEventListener('keydown', onGlobalKeydown)
})

onBeforeUnmount(() => {
  system.stopPolling()
  captures.stopWatchingPoll()
  window.removeEventListener('keydown', onGlobalKeydown)
  if (stopThemeWatch) stopThemeWatch()
  if (reminderTimer) clearInterval(reminderTimer)
  if (updateTimer) clearTimeout(updateTimer)
})
</script>

<template>
  <div class="relative flex h-full flex-col overflow-hidden">
    <!-- 网页级动态粒子与极光星云背景引擎 -->
    <AmbientCanvas />

    <TopBar
      v-if="!isLoginPage"
      class="relative z-20"
      :active="activeSection"
      @open-palette="paletteOpen = true"
      @open-onboarding="onboardingOpen = true"
    />

    <div
      v-if="showUpdateBanner"
      class="relative z-15 mx-4 mt-2 flex items-center justify-between gap-3 rounded-xl border border-accent/30 bg-accent-soft/80 px-4 py-2 text-[12.5px] text-ink backdrop-blur-md"
    >
      <div class="flex flex-wrap items-center gap-2">
        <span class="rounded-full bg-accent px-2 py-0.5 text-[11px] font-semibold text-white">新版本</span>
        <span class="font-medium">
          发现 GitHub 新版本 {{ system.updateInfo.latest_tag || `v${system.updateInfo.latest_version}` }}
        </span>
        <span class="text-ink-2">（当前 v{{ system.updateInfo.current_version }}）</span>
        <span v-if="system.updateInfo.release_name" class="text-ink-2 truncate max-w-md">
          · {{ system.updateInfo.release_name }}
        </span>
      </div>
      <div class="flex shrink-0 items-center gap-2">
        <a
          :href="system.updateInfo.asset_url || system.updateInfo.release_url"
          target="_blank"
          rel="noopener noreferrer"
          class="rounded-lg bg-accent px-2.5 py-1 text-[11.5px] font-medium text-white hover:opacity-90"
        >
          前往下载
        </a>
        <button
          class="rounded-lg px-1.5 py-0.5 text-[12px] text-ink-2 hover:bg-surface-2 hover:text-ink"
          aria-label="忽略本次更新提醒"
          @click="system.dismissUpdate()"
        >
          ✕
        </button>
      </div>
    </div>

    <main class="relative z-10 flex min-h-0 flex-1 flex-col overflow-hidden">
      <router-view v-slot="{ Component }">
        <component :is="Component" />
      </router-view>
    </main>

    <CommandPalette :open="paletteOpen" @close="paletteOpen = false" />
    <OnboardingModal
      :open="onboardingOpen"
      @close="finishOnboarding"
      @goto-settings="finishAndGoSettings"
    />
    <NoticeDetail />
    <AssistantDock />
    <ToastHost />
  </div>
</template>

<style scoped>
.fade-enter-active,
.fade-leave-active {
  transition: opacity 150ms ease, transform 180ms cubic-bezier(0.22, 1, 0.36, 1);
}
.fade-enter-from {
  opacity: 0;
  transform: translateY(5px);
}
.fade-leave-to {
  opacity: 0;
}
</style>
