<script setup>
/**
 * 网页级通知卡片 —— 带分类色标、AI 洞察摘要、悬停一键「+ 日历 / 收藏 / 标已读」。
 */
import { computed, ref } from 'vue'
import CategoryTag from './CategoryTag.vue'
import CountdownBadge from './CountdownBadge.vue'
import { localDateStr, useCalendarStore } from '@/stores/calendar'
import { useNoticesStore } from '@/stores/notices'
import { useUiStore } from '@/stores/ui'
import { shortDate } from '@/utils/datetime'
import { aiDisplayState, noticeCategory } from '@/utils/notice'

const props = defineProps({
  notice: { type: Object, required: true },
  active: { type: Boolean, default: false },
})

defineEmits(['open'])

const calendar = useCalendarStore()
const notices = useNoticesStore()
const ui = useUiStore()
const addedCal = ref(false)

const category = computed(() => noticeCategory(props.notice))
const unread = computed(() => props.notice.user_status === 'unread')
const starred = computed(() => props.notice.user_status === 'starred')
const aiState = computed(() => aiDisplayState(props.notice))

function quickToggleStar(e) {
  e.stopPropagation()
  notices.setStatus(props.notice.id, starred.value ? 'read' : 'starred')
}

function quickToggleRead(e) {
  e.stopPropagation()
  notices.setStatus(props.notice.id, unread.value ? 'read' : 'unread')
}

async function quickAddCalendar(e) {
  e.stopPropagation()
  const targetDate = props.notice.ai_deadline || localDateStr()
  try {
    await calendar.createTask({
      title: props.notice.title,
      task_date: targetDate,
      category: category.value || '教务',
      description: props.notice.ai_summary || '',
      source_type: 'notice',
      notice_id: props.notice.id,
    })
    addedCal.value = true
    ui.success(`已加入 ${targetDate} 的日历`)
  } catch (err) {
    ui.error(`添加失败：${err.message}`)
  }
}
</script>

<template>
  <article
    class="glass-stage group relative grid cursor-pointer grid-cols-[72px_1fr_auto] items-start gap-4 rounded-2xl
           px-5 py-4 transition-all duration-200 hover:-translate-y-0.5 hover:border-line-2
           hover:shadow-[0_14px_34px_-10px_rgba(79,70,229,0.22)]"
    :class="[!unread && 'opacity-78', active && 'ring-2 ring-accent']"
    @click="$emit('open', notice)"
  >
    <span
      v-if="unread"
      class="absolute inset-y-3 left-0 w-[3.5px] rounded-r-full bg-gradient-to-b from-[#818cf8] via-[#22d3ee] to-[#a855f7] shadow-[0_0_12px_rgba(56,189,248,0.55)]"
    />

    <!-- 左栏：紧迫度或日期 -->
    <div class="flex flex-col items-center gap-1 pt-0.5">
      <CountdownBadge :deadline="notice.ai_deadline" compact />
      <span v-if="!notice.ai_deadline && notice.publish_date" class="tnum text-[11.5px] font-medium text-ink-3">
        {{ shortDate(notice.publish_date) }}
      </span>
    </div>

    <!-- 中栏：核心阅读层级 -->
    <div class="min-w-0">
      <h3 class="line-clamp-2 text-[14.5px] font-semibold leading-snug text-ink">
        {{ notice.title }}
      </h3>

      <div class="mt-1.5 flex flex-wrap items-center gap-2 text-[12px] text-ink-3">
        <CategoryTag :category="category" />
        <span v-if="notice.department" class="truncate text-ink-2">{{ notice.department }}</span>
        <span v-if="notice.ai_deadline && notice.publish_date" class="tnum">
          · {{ shortDate(notice.publish_date) }}
        </span>
        <span v-if="notice.has_attachment" class="rounded bg-surface-3 px-1.5 py-px text-[10.5px] text-ink-2">
          含附件
        </span>
        <span v-if="starred" class="text-cat-amber" title="已收藏">★</span>
      </div>

      <div
        v-if="aiState === 'summary'"
        class="mt-2.5 flex items-center gap-2 rounded-xl bg-surface-2 px-3 py-1.5 text-[12.5px] text-ink-2"
      >
        <span class="chip !bg-accent-soft !px-1.5 !py-0 !text-[10.5px] !text-accent-text">AI</span>
        <span class="min-w-0 flex-1 truncate">{{ notice.ai_summary }}</span>
      </div>
      <p v-else-if="aiState === 'title_only'" class="mt-2 text-[12px] text-ink-3">
        已自动分类 · 点开可补抓正文并提取截止日期
      </p>
      <div v-else-if="aiState === 'pending'" class="mt-2.5">
        <span class="skeleton block h-3 w-2/5" />
      </div>
    </div>

    <!-- 右栏：悬停浮现快捷动作 -->
    <div class="flex flex-col items-end gap-1 opacity-0 transition-opacity duration-150 group-hover:opacity-100">
      <button
        class="rounded-lg bg-accent-soft px-2.5 py-1 text-[11.5px] font-medium text-accent-text transition hover:brightness-95"
        title="将此通知加入日历日程"
        @click="quickAddCalendar"
      >
        {{ addedCal ? '✓ 已入日历' : '+ 日历' }}
      </button>
      <div class="flex items-center gap-1">
        <button
          class="rounded-lg px-2 py-0.5 text-[11px] transition"
          :class="starred ? 'bg-cat-amber-soft text-cat-amber' : 'text-ink-3 hover:bg-surface-3 hover:text-ink'"
          @click="quickToggleStar"
        >
          {{ starred ? '★' : '☆ 收藏' }}
        </button>
        <button
          class="rounded-lg px-2 py-0.5 text-[11px] text-ink-3 transition hover:bg-surface-3 hover:text-ink"
          @click="quickToggleRead"
        >
          {{ unread ? '已读' : '未读' }}
        </button>
      </div>
    </div>
  </article>
</template>
