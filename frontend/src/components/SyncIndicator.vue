<script setup>
/**
 * 顶栏的活动指示器 + 详情浮层。
 *
 * DESIGN.md 9.2：「顶栏显示 [同步中 3/6]，点击可展开详情」。
 * 空闲时显示上次同步时间（"3 分钟前"），而不是留白 ——
 * 用户需要随时能确认"采集还在正常工作"，这是「不遗漏」定位的可靠性保障。
 */
import { computed, ref } from 'vue'
import { useSystemStore } from '@/stores/system'
import { formatDuration, humanizeSince } from '@/utils/datetime'

const system = useSystemStore()
const open = ref(false)

const activity = computed(() => system.activityText)

const lastSync = computed(() => {
  const t = system.scheduler?.last_success_at
  return t ? humanizeSince(t) : '从未同步'
})

const syncPage = computed(() => {
  const p = system.sync
  if (!p.max_pages) return ''
  return `第 ${p.current_page || 0} / ${p.max_pages} 页`
})

const contentProgress = computed(() => {
  const p = system.content?.progress || {}
  return `${p.done || 0} / ${p.total || 0}`
})

const queue = computed(() => system.aiQueue || {})

/** 调度器为什么没在跑 —— 最常见的原因是"还没登录"，这不是故障。 */
const skipReason = computed(() => system.scheduler?.last_skip_reason || '')

const nextRun = computed(() => {
  const t = system.scheduler?.next_run_at
  if (!t) return '未安排'
  const ms = new Date(t).getTime() - Date.now()
  if (Number.isNaN(ms)) return '未安排'
  if (ms <= 0) return '即将触发'
  return `${formatDuration(ms / 1000)}后`
})

const detailRows = computed(() => [
  { label: '同步', value: system.syncRunning ? syncPage.value || '进行中' : lastSync.value },
  { label: '正文', value: contentProgress.value },
  {
    label: 'AI 队列',
    value: `待处理 ${queue.value.pending || 0} · 完成 ${queue.value.done || 0}` +
      (queue.value.failed ? ` · 失败 ${queue.value.failed}` : ''),
  },
  { label: '下次同步', value: nextRun.value },
])
</script>

<template>
  <div class="relative">
    <button
      class="flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-[12.5px] transition"
      :class="
        activity
          ? 'bg-accent-soft text-accent-text'
          : 'text-ink-3 hover:bg-surface-3 hover:text-ink-2'
      "
      @click="open = !open"
    >
      <span
        v-if="activity"
        class="h-2 w-2 flex-none animate-pulse rounded-full bg-accent"
      />
      <span class="tnum">{{ activity || `上次同步 ${lastSync}` }}</span>
      <span class="text-[10px] opacity-70">▾</span>
    </button>

    <!-- 浮层：点外部关闭由下面的遮罩负责，不依赖全局事件监听 -->
    <div v-if="open" class="fixed inset-0 z-30" @click="open = false" />

    <div
      v-if="open"
      class="absolute right-0 z-40 mt-1.5 w-[268px] rounded-xl border border-line
             bg-surface p-3 shadow-drawer"
    >
      <div class="mb-2 flex items-center justify-between">
        <span class="text-[12px] font-semibold text-ink">采集状态</span>
        <span
          class="chip"
          :class="
            system.authState === 'ok'
              ? 'bg-ok-soft text-ok'
              : system.authState === 'login_required'
                ? 'bg-urgent-soft text-urgent'
                : 'bg-surface-3 text-ink-3'
          "
        >
          {{
            system.authState === 'ok'
              ? '已登录'
              : system.authState === 'login_required'
                ? '需登录'
                : system.authState === 'waf_blocked'
                  ? '被拦截'
                  : '未检测'
          }}
        </span>
      </div>

      <div
        v-for="row in detailRows"
        :key="row.label"
        class="flex items-baseline justify-between py-[3px] text-[12px]"
      >
        <span class="text-ink-3">{{ row.label }}</span>
        <span class="tnum text-ink-2">{{ row.value }}</span>
      </div>

      <p
        v-if="skipReason"
        class="mt-2 border-t border-line pt-2 text-[11.5px] leading-snug text-ink-3"
      >
        上次定时同步被跳过：{{ skipReason }}
      </p>

      <p
        v-if="!system.llmConfigured"
        class="mt-2 border-t border-line pt-2 text-[11.5px] leading-snug text-ink-3"
      >
        未配置大模型 API Key，正在用规则引擎兜底分类（软件功能完整可用）。
      </p>
    </div>
  </div>
</template>
