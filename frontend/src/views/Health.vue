<script setup>
/**
 * 源健康看板。
 *
 * 这是「不遗漏」定位的可靠性保障 —— 用户必须永远知道采集是否在工作，
 * 而不是某天发现"原来已经两周没抓到东西了"。
 *
 * 所以每个源都明确回答三个问题：
 *   1. 现在什么状态？（需要用户操作 / 正常 / 重试中）
 *   2. 上次成功是什么时候？
 *   3. 如果出问题，具体是什么问题、我该做什么？
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import SpotlightCard from '@/components/SpotlightCard.vue'
import { syncSource } from '@/api/system'
import { useSourcesStore } from '@/stores/sources'
import { useSystemStore } from '@/stores/system'
import { useUiStore } from '@/stores/ui'
import { humanizeSince } from '@/utils/datetime'
import { healthRank, healthStyle } from '@/utils/health'

function goLogin() {
  system.reopenLoginGate()
  router.push({ name: 'login' })
}

const router = useRouter()
const sources = useSourcesStore()
const system = useSystemStore()
const ui = useUiStore()

const expanded = ref(null)
const syncingId = ref(null)

const list = computed(() =>
  [...sources.items].sort(
    (a, b) => healthRank(a.health_status) - healthRank(b.health_status) || a.id - b.id
  )
)

const summary = computed(() => sources.dashboard || {})

async function toggleLogs(id) {
  if (expanded.value === id) {
    expanded.value = null
    return
  }
  expanded.value = id
  await sources.loadLogs(id)
}

async function syncOne(id) {
  syncingId.value = id
  try {
    const res = await syncSource(id)
    const map = {
      ok: ['success', `同步完成，新增 ${res.inserted} 条`],
      login_required: ['warn', '登录状态已失效，需要重新登录'],
      waf_blocked: ['warn', '访问被安全策略拦截，稍后会自动重试'],
      error: ['error', res.message || '同步失败'],
    }
    const [type, msg] = map[res.status] || ['info', res.message || '完成']
    ui[type](msg)
    if (res.status === 'login_required') goLogin()
    await Promise.all([sources.load(), system.refresh()])
  } catch (e) {
    ui.error(`同步失败：${e.message}`)
  } finally {
    syncingId.value = null
  }
}

onMounted(() => sources.load())
</script>

<template>
  <div class="min-h-0 flex-1 overflow-y-auto px-6 py-5">
    <div class="mx-auto max-w-5xl">
      <div class="mb-5">
        <span class="chip bg-accent-soft text-[11px] font-semibold uppercase tracking-wider text-accent-text">
          HEALTH MONITOR
        </span>
        <h1 class="display-title mt-1.5 text-[22px] font-bold text-ink">源健康看板</h1>
        <p class="mt-1 text-[12.5px] text-ink-3">
          采集是否正常工作，这里必须能一眼看出来 —— 而不是等发现"好久没抓到东西了"。
        </p>
      </div>

      <!-- 汇总 -->
      <div class="mb-5 grid grid-cols-2 gap-3 sm:grid-cols-4">
        <SpotlightCard
          v-for="s in [
            { label: '信息源', value: summary.total || 0, tone: 'text-ink' },
            { label: '正常', value: summary.healthy || 0, tone: 'text-ok' },
            { label: '需关注', value: summary.needs_attention || 0, tone: 'text-soon' },
            { label: '需你操作', value: summary.needs_user_action || 0, tone: 'text-urgent' },
          ]"
          :key="s.label"
          class="rounded-[20px] px-4 py-3.5"
        >
          <div class="tnum text-[24px] font-bold leading-tight" :class="s.tone">{{ s.value }}</div>
          <div class="mt-0.5 text-[11.5px] text-ink-3">{{ s.label }}</div>
        </SpotlightCard>
      </div>

      <!-- 源列表 -->
      <SpotlightCard v-if="!list.length" :interactive="false" class="rounded-[24px] py-14 text-center">
        <p class="mb-3 text-[13px] text-ink-3">还没有配置任何信息源</p>
        <button class="btn-ghost" @click="$router.push('/sources')">去添加信息源</button>
      </SpotlightCard>

      <SpotlightCard
        v-for="s in list"
        :key="s.id"
        class="mb-3 rounded-[22px] px-5 py-4"
      >
        <div class="flex flex-wrap items-center gap-2.5">
          <span class="h-2 w-2 flex-none rounded-full" :class="healthStyle(s.health_status).dot" />
          <span class="text-[14px] font-semibold text-ink">{{ s.name }}</span>
          <span class="chip" :class="healthStyle(s.health_status).text + ' bg-surface-3'">
            {{ s.health_text }}
          </span>
          <span v-if="!s.enabled" class="chip bg-surface-3 text-ink-3">已停用</span>
          <div class="flex-1" />
          <button
            class="btn-ghost !py-1 !text-[12px]"
            :disabled="syncingId === s.id"
            @click="syncOne(s.id)"
          >
            {{ syncingId === s.id ? '同步中…' : '立即同步' }}
          </button>
          <button class="btn-quiet !py-1 !text-[12px]" @click="toggleLogs(s.id)">
            {{ expanded === s.id ? '收起日志' : '查看日志' }}
          </button>
        </div>

        <div class="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-[11.5px] text-ink-3">
          <span>上次同步：{{ humanizeSince(s.last_sync_at) }}</span>
          <span>上次成功：{{ humanizeSince(s.last_success_at) }}</span>
          <span v-if="s.consecutive_failures > 0" class="text-soon">
            连续失败 {{ s.consecutive_failures }} 次
          </span>
        </div>

        <p v-if="s.health_detail" class="mt-1.5 text-[12px] leading-snug text-ink-2">
          {{ s.health_detail }}
        </p>

        <p v-if="s.last_error" class="mt-1.5 text-[11.5px] leading-snug text-urgent">
          {{ s.last_error }}
        </p>

        <!-- 需要用户操作时给出明确指引，而不是只标红 -->
        <button
          v-if="s.needs_user_action"
          class="mt-2 rounded-lg bg-urgent-soft px-3 py-1.5 text-[12px] text-urgent hover:opacity-90"
          @click="goLogin"
        >
          {{ s.health_status === 'login_required' ? '去登录 →' : '检查页面结构 →' }}
        </button>

        <!-- 健康日志 -->
        <div v-if="expanded === s.id" class="mt-3 border-t border-line pt-3">
          <div v-if="!sources.logs.length" class="text-[12px] text-ink-3">暂无日志</div>
          <div
            v-for="(log, i) in sources.logs"
            :key="i"
            class="flex gap-3 border-b border-line py-1.5 text-[11.5px] last:border-0"
          >
            <span class="tnum w-[132px] flex-none text-ink-3">
              {{ String(log.created_at || '').replace('T', ' ').slice(0, 16) }}
            </span>
            <span class="w-[104px] flex-none text-ink-2">{{ log.event }}</span>
            <span class="min-w-0 flex-1 truncate text-ink-3" :title="log.message">
              {{ log.message || '' }}
            </span>
          </div>
        </div>
      </SpotlightCard>
    </div>
  </div>
</template>
