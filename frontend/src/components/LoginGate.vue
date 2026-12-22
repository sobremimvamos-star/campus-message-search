<script setup>
/**
 * 登录引导页 —— 本项目特有（深技大公文通在 aTrust 零信任网关之后）。
 *
 * 设计要点（见 DESIGN.md 9.1）：
 *   · **不出现账号密码输入框** —— 凭证只进入学校官方页面，
 *     本程序不接触、不存储、不转发
 *   · 明确告知"登录一次，本次使用期间免登录"，管理用户预期
 *   · 「手动粘贴导入」作为**并列选项**，而不是藏在角落 ——
 *     这是"信息不遗漏"定位的最后防线
 *   · 认证失效时仍可查看已缓存的通知
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import SpotlightCard from './SpotlightCard.vue'
import { useSystemStore } from '@/stores/system'
import { useUiStore } from '@/stores/ui'
import { formatDuration } from '@/utils/datetime'

const router = useRouter()
const system = useSystemStore()
const ui = useUiStore()

const starting = ref(false)
const restoring = ref(false)

const login = computed(() => system.login)
const waiting = computed(() => login.value.active)
const phase = computed(() => login.value.phase)

/** 已等待秒数：本地计时比轮询更平滑（每秒都在动）。 */
const elapsed = ref(0)
let ticker = null

function startTicker() {
  stopTicker()
  updateElapsed()
  ticker = setInterval(() => {
    updateElapsed()
  }, 1000)
}

function updateElapsed() {
  const startedAt = login.value.started_at
  const startedAtMs = startedAt ? Date.parse(startedAt) : NaN
  elapsed.value = Number.isFinite(startedAtMs)
    ? Math.max(0, Math.floor((Date.now() - startedAtMs) / 1000))
    : 0
}

function stopTicker() {
  if (ticker) {
    clearInterval(ticker)
    ticker = null
  }
}

async function openLogin() {
  if (starting.value) return
  starting.value = true
  try {
    await system.startLogin()
    ui.info('已打开登录窗口，请在窗口中完成登录')
  } catch (e) {
    ui.error(`无法打开登录窗口：${e.message}`)
  } finally {
    starting.value = false
  }
}

async function cancel() {
  stopTicker()
  await system.cancelLogin()
  ui.info('已取消等待。浏览器窗口不会自动关闭。')
}

/** 用户说"我登录好了" —— 主动复检一次，不用等下一轮轮询。 */
async function recheck() {
  stopTicker()
  try {
    const res = await system.recheckAuth()
    if (res.auth_state === 'ok') {
      ui.success('登录成功，已开始同步')
      router.push({ name: 'inbox' })
    } else {
      ui.warn('还没有检测到登录状态，请确认已在浏览器窗口中完成登录')
      startTicker()
    }
  } catch (e) {
    ui.error(`检测失败：${e.message}`)
  }
}

async function restore() {
  if (restoring.value) return
  restoring.value = true
  try {
    await system.restoreWindow()
    ui.info('已还原浏览器窗口')
  } catch (e) {
    ui.error(`还原失败：${e.message}`)
  } finally {
    restoring.value = false
  }
}

// 等待期间本地每秒计时（比 1 秒轮询更平滑），结束时停掉
watch(waiting, (on) => (on ? startTicker() : stopTicker()), { immediate: true })

onBeforeUnmount(stopTicker)
</script>

<template>
  <div class="relative flex h-full items-center justify-center overflow-y-auto px-6 py-10">
    <SpotlightCard prism :interactive="false" class="w-full max-w-[840px] rounded-[28px] p-8 md:p-10">
      <!-- ============ 等待中 ============ -->
      <div v-if="waiting" class="mx-auto max-w-[420px] text-center">
        <div class="mx-auto mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-accent-soft text-accent-text">
          <svg class="h-7 w-7 animate-spin" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M21 12a9 9 0 1 1-6.219-8.56" />
          </svg>
        </div>
        <h2 class="display-title mb-2 text-[22px] font-bold text-ink">正在等待你完成登录…</h2>
        <p class="mb-5 text-[13.5px] leading-relaxed text-ink-2">
          请在弹出的浏览器窗口中输入学号，获取并输入验证码
        </p>

        <div class="mb-2 h-1.5 overflow-hidden rounded-full bg-surface-3">
          <div class="h-full w-1/3 animate-pulse rounded-full bg-accent" />
        </div>
        <p class="tnum mb-6 text-[12px] text-ink-3">已等待 {{ formatDuration(elapsed) }}</p>

        <div class="flex gap-3">
          <button class="btn-ghost flex-1" @click="cancel">取消</button>
          <button class="btn-primary flex-1" @click="recheck">我已登录好了</button>
        </div>

        <p class="mt-5 text-[12px] leading-relaxed text-ink-3">
          窗口可最小化，不影响操作电脑 ·
          <button class="text-accent-text hover:underline disabled:opacity-50" :disabled="restoring" @click="restore">
            还原浏览器窗口
          </button>
        </p>
      </div>

      <!-- ============ 网页级分栏欢迎页 ============ -->
      <div v-else class="grid grid-cols-1 items-center gap-8 md:grid-cols-12">
        <div class="space-y-4 md:col-span-6">
          <span class="chip bg-accent-soft text-[11px] font-semibold uppercase tracking-wider text-accent-text">
            SZTU CAMPUS STUDIO
          </span>
          <h2 class="display-title text-[26px] font-bold leading-tight text-ink">
            连接校园统一身份认证
          </h2>
          <p class="text-[13.5px] leading-relaxed text-ink-2">
            深技大公文通位于零信任网关之后，登录一次后在本次打开期间自动后台同步，绝不接触、不存储你的密码。
          </p>

          <div class="space-y-2.5 pt-2">
            <div class="flex items-center gap-3 rounded-2xl bg-surface-2 px-3.5 py-2.5 text-[12.5px] text-ink-2">
              <span class="flex h-6 w-6 flex-none items-center justify-center rounded-full bg-accent-soft text-[11px] font-bold text-accent-text">1</span>
              <span>点击右侧打开校园官方登录窗</span>
            </div>
            <div class="flex items-center gap-3 rounded-2xl bg-surface-2 px-3.5 py-2.5 text-[12.5px] text-ink-2">
              <span class="flex h-6 w-6 flex-none items-center justify-center rounded-full bg-accent-soft text-[11px] font-bold text-accent-text">2</span>
              <span>完成学号与验证码验证</span>
            </div>
            <div class="flex items-center gap-3 rounded-2xl bg-surface-2 px-3.5 py-2.5 text-[12.5px] text-ink-2">
              <span class="flex h-6 w-6 flex-none items-center justify-center rounded-full bg-accent-soft text-[11px] font-bold text-accent-text">3</span>
              <span>自动最小化并同步全部最新公文</span>
            </div>
          </div>
        </div>

        <div class="flex flex-col gap-3 rounded-2xl border border-line bg-surface-2 p-6 md:col-span-6">
          <button class="btn-primary btn-shimmer w-full !py-3 !text-[14px]" :disabled="starting" @click="openLogin">
            {{ starting ? '正在打开浏览器…' : '打开官方登录窗口 →' }}
          </button>

          <button class="btn-ghost w-full !py-2.5" @click="router.push({ name: 'import' })">
            手动粘贴公文通网页 / 文本
          </button>

          <div class="my-1 flex items-center gap-3 text-[11.5px] text-ink-3">
            <span class="h-px flex-1 bg-line" />
            <span>或先使用离线工作台</span>
            <span class="h-px flex-1 bg-line" />
          </div>

          <div class="grid grid-cols-2 gap-2">
            <button
              class="rounded-xl border border-line bg-surface px-3 py-2 text-[12.5px] font-medium text-ink transition hover:border-accent"
              @click="system.dismissLoginGate(); router.push({ name: 'captures' })"
            >
              信息截取池 →
            </button>
            <button
              class="rounded-xl border border-line bg-surface px-3 py-2 text-[12.5px] font-medium text-ink transition hover:border-accent"
              @click="system.dismissLoginGate(); router.push({ name: 'calendar' })"
            >
              日历日程 →
            </button>
          </div>

          <button
            v-if="system.noticeTotal"
            class="mt-1 text-center text-[12px] text-accent-text hover:underline"
            @click="system.dismissLoginGate(); router.push({ name: 'inbox' })"
          >
            先查看已缓存的 {{ system.noticeTotal.toLocaleString() }} 条通知 →
          </button>
        </div>
      </div>
    </SpotlightCard>
  </div>
</template>
