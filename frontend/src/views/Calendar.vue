<script setup>
/**
 * 网页级空间日程手账 —— 杂志标题排印 + 互动圆环进度 + 精致浮动日期格 + 当日工作卡。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import SpotlightCard from '@/components/SpotlightCard.vue'
import { exportCalendarIcsUrl } from '@/api/calendar'
import { localDateStr, localMonthStr, useCalendarStore } from '@/stores/calendar'
import { useCapturesStore } from '@/stores/captures'
import { useNoticesStore } from '@/stores/notices'
import { useUiStore } from '@/stores/ui'

const CATEGORIES = ['个人', '教务', '科研', '竞赛', '讲座', '奖学金', '就业', '活动', '行政']
const WEEKDAYS = ['一', '二', '三', '四', '五', '六', '日']
const EN_MONTHS = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
]

const router = useRouter()
const cal = useCalendarStore()
const captures = useCapturesStore()
const notices = useNoticesStore()
const ui = useUiStore()

const todayStr = localDateStr()
const saving = ref(false)
const composerOpen = ref(false)
const previewImage = ref('')
const draggingTaskId = ref(null)
const dragOverDate = ref('')

const newTask = reactive({
  title: '',
  due_time: '',
  category: '个人',
  priority: 'normal',
  description: '',
})

const yearMonth = computed(() => {
  const [y, m] = cal.month.split('-').map(Number)
  return { year: y, month: m, enName: EN_MONTHS[(m - 1) % 12] || '' }
})

const selectedParts = computed(() => {
  const [y, m, d] = cal.selectedDate.split('-').map(Number)
  const dt = new Date(y, m - 1, d)
  const names = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']
  return {
    dayNum: String(d).padStart(2, '0'),
    ym: `${y} 年 ${m} 月`,
    weekday: names[dt.getDay()] || '',
  }
})

const monthCells = computed(() => {
  const { year, month } = yearMonth.value
  const first = new Date(year, month - 1, 1)
  const startOffset = (first.getDay() + 6) % 7
  const daysInMonth = new Date(year, month, 0).getDate()

  const cells = []
  for (let i = 0; i < startOffset; i++) {
    cells.push({ empty: true, key: `e-start-${i}` })
  }
  for (let d = 1; d <= daysInMonth; d++) {
    const iso = `${year}-${String(month).padStart(2, '0')}-${String(d).padStart(2, '0')}`
    const colIdx = (startOffset + d - 1) % 7
    cells.push({ empty: false, day: d, date: iso, key: iso, weekend: colIdx >= 5 })
  }
  while (cells.length % 7 !== 0) {
    cells.push({ empty: true, key: `e-end-${cells.length}` })
  }
  return cells
})

const tasksByDate = computed(() => {
  const map = {}
  for (const t of cal.tasks) {
    if (!map[t.task_date]) map[t.task_date] = []
    map[t.task_date].push(t)
  }
  return map
})

const noticesByDate = computed(() => {
  const map = {}
  for (const n of cal.portalNotices) {
    const d = n.ai_deadline
    if (!d) continue
    if (!map[d]) map[d] = []
    map[d].push(n)
  }
  return map
})

const selectedTasks = computed(() => tasksByDate.value[cal.selectedDate] || [])
const selectedPortalNotices = computed(() => noticesByDate.value[cal.selectedDate] || [])

const dayDoneCount = computed(() => selectedTasks.value.filter((t) => t.status === 'done').length)
const dayRingOffset = computed(() => {
  const total = selectedTasks.value.length
  const r = 18
  const c = 2 * Math.PI * r
  if (!total) return c
  return c * (1 - dayDoneCount.value / total)
})

function shiftMonth(delta) {
  const { year, month } = yearMonth.value
  const dt = new Date(year, month - 1 + delta, 1)
  cal.loadMonth(localMonthStr(dt))
}

function goToday() {
  const now = new Date()
  cal.selectedDate = localDateStr(now)
  cal.loadMonth(localMonthStr(now))
}

async function addTaskUnderSelectedDate() {
  const title = newTask.title.trim()
  if (!title) {
    ui.warn('写一句任务再回车吧')
    return
  }
  saving.value = true
  try {
    await cal.createTask({
      title,
      task_date: cal.selectedDate,
      due_time: newTask.due_time,
      category: newTask.category,
      priority: newTask.priority,
      description: newTask.description,
    })
    newTask.title = ''
    newTask.due_time = ''
    newTask.description = ''
    ui.success(`已写入 ${cal.selectedDate}`)
  } catch (e) {
    ui.error(`添加失败：${e.message}`)
  } finally {
    saving.value = false
  }
}

async function toggleTask(task) {
  try {
    await cal.toggleDone(task)
  } catch (e) {
    ui.error(`更新失败：${e.message}`)
  }
}

async function deleteTask(task) {
  try {
    await cal.removeTask(task.id)
    ui.info(`已删除「${task.title}」`)
  } catch (e) {
    ui.error(`删除失败：${e.message}`)
  }
}

function openPortalNotice(noticeId) {
  notices.open(noticeId)
}

function onDragTaskStart(e, task) {
  draggingTaskId.value = task.id
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', String(task.id))
  }
}

function onDragEnd() {
  draggingTaskId.value = null
  dragOverDate.value = ''
}

function onCellDragOver(isoDate) {
  if (!isoDate || !draggingTaskId.value) return
  dragOverDate.value = isoDate
}

function onCellDragLeave(isoDate) {
  if (dragOverDate.value === isoDate) {
    dragOverDate.value = ''
  }
}

async function onCellDrop(targetDate) {
  const id = draggingTaskId.value
  dragOverDate.value = ''
  draggingTaskId.value = null
  if (!id || !targetDate) return
  const task = cal.tasks.find((x) => x.id === id)
  if (!task || task.task_date === targetDate) return
  try {
    await cal.updateTask(id, { task_date: targetDate })
    cal.selectedDate = targetDate
    ui.success(`已调整至 ${targetDate}`)
  } catch (e) {
    ui.error(`改期失败：${e.message}`)
  }
}

function downloadIcs() {
  const url = exportCalendarIcsUrl({ includeNotices: true })
  const a = document.createElement('a')
  a.href = url
  a.download = 'campus-schedule.ics'
  document.body.appendChild(a)
  a.click()
  a.remove()
  ui.success('已生成 .ics 日历文件，可导入系统或手机日历')
}

onMounted(() => {
  cal.loadMonth(cal.month)
  captures.refreshStatus()
})
</script>

<template>
  <div class="flex min-h-0 min-w-0 flex-1 gap-5 overflow-hidden px-6 pb-5 pt-3">
    <!-- 左主台：月历视觉舞台 -->
    <SpotlightCard prism :interactive="false" class="flex min-w-0 flex-1 flex-col overflow-hidden rounded-[26px] p-5">
      <div class="flex h-full flex-col">
        <!-- 编辑排印式抬头 -->
        <div class="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div class="flex items-baseline gap-3">
            <h1 class="display-title tnum text-[26px] font-bold text-ink">
              {{ yearMonth.month }}月
            </h1>
            <span class="font-serif text-[16px] italic text-ink-3">
              {{ yearMonth.enName }} {{ yearMonth.year }}
            </span>

            <div class="ml-2 flex items-center gap-1 rounded-xl bg-surface-2 p-1">
              <button class="btn-quiet !px-2.5 !py-1 !text-[12px]" @click="shiftMonth(-1)">‹</button>
              <button class="btn-quiet !px-3 !py-1 !text-[12px] font-semibold" @click="goToday">
                今天
              </button>
              <button class="btn-quiet !px-2.5 !py-1 !text-[12px]" @click="shiftMonth(1)">›</button>
            </div>
          </div>

          <div class="flex flex-wrap items-center gap-3 text-[12px] text-ink-2">
            <span class="chip bg-surface-2 text-ink-2">
              本月 {{ cal.tasks.length }} 任务 · {{ cal.portalNotices.length }} 截止
            </span>
            <button
              class="btn-ghost !py-1.5 !text-[12px]"
              title="导出近半年任务与截止项为标准 .ics 文件，导入系统/手机日历"
              @click="downloadIcs"
            >
              导出 .ics
            </button>
            <button
              v-if="captures.pendingCount > 0"
              class="btn-primary !py-1.5 !text-[12px]"
              @click="router.push({ name: 'captures' })"
            >
              分配 {{ captures.pendingCount }} 条截取 →
            </button>
          </div>
        </div>

        <div class="grid grid-cols-7 gap-2 pb-2 text-center text-[11.5px] font-semibold uppercase tracking-wider text-ink-3">
          <div v-for="w in WEEKDAYS" :key="w">周{{ w }}</div>
        </div>

        <div class="grid min-h-0 flex-1 grid-cols-7 gap-2 overflow-y-auto pr-0.5">
          <div
            v-for="cell in monthCells"
            :key="cell.key"
            class="group/cell flex min-h-[90px] min-w-0 flex-col rounded-2xl border p-2 transition-all duration-200"
            :class="
              cell.empty
                ? 'border-transparent bg-transparent'
                : dragOverDate === cell.date
                  ? 'cursor-copy border-accent bg-accent-soft ring-2 ring-accent'
                  : cal.selectedDate === cell.date
                    ? 'cursor-pointer border-accent bg-accent-soft shadow-sm ring-2 ring-accent-soft'
                    : cell.weekend
                      ? 'cursor-pointer border-line bg-surface-2 hover:-translate-y-0.5 hover:border-line-2'
                      : 'cursor-pointer border-line bg-surface hover:-translate-y-0.5 hover:border-line-2 hover:shadow-sm'
            "
            @click="!cell.empty && (cal.selectedDate = cell.date)"
            @dragover.prevent="!cell.empty && onCellDragOver(cell.date)"
            @dragleave="!cell.empty && onCellDragLeave(cell.date)"
            @drop.prevent="!cell.empty && onCellDrop(cell.date)"
          >
            <template v-if="!cell.empty">
              <div class="flex items-center justify-between">
                <span
                  class="tnum inline-flex h-6 w-6 items-center justify-center rounded-full text-[12px] font-semibold transition"
                  :class="
                    cell.date === todayStr
                      ? 'bg-gradient-to-br from-accent to-[#06b6d4] text-white shadow-[0_0_16px_rgba(79,70,229,0.45)]'
                      : 'text-ink'
                  "
                >
                  {{ cell.day }}
                </span>

                <span
                  class="text-[11px] font-bold text-accent-text opacity-0 transition group-hover/cell:opacity-80"
                  title="点击此日期写任务"
                >
                  +
                </span>
              </div>

              <div class="mt-1.5 flex flex-col gap-1 overflow-hidden">
                <div
                  v-for="t in (tasksByDate[cell.date] || []).slice(0, 2)"
                  :key="`t-${t.id}`"
                  draggable="true"
                  class="cursor-grab truncate rounded-r-lg border-l-[3px] px-1.5 py-0.5 text-[10.5px] font-medium active:cursor-grabbing"
                  :class="
                    t.status === 'done'
                      ? 'border-line-2 bg-surface-3 text-ink-3 line-through'
                      : 'border-accent bg-accent-soft text-accent-text'
                  "
                  title="可拖动到其他日期改期"
                  @dragstart.stop="onDragTaskStart($event, t)"
                  @dragend="onDragEnd"
                >
                  {{ t.title }}
                </div>
                <div
                  v-for="n in (noticesByDate[cell.date] || []).slice(0, 2)"
                  :key="`n-${n.id}`"
                  class="truncate rounded-r-lg border-l-[3px] border-cat-amber bg-cat-amber-soft px-1.5 py-0.5 text-[10.5px] font-medium text-cat-amber transition hover:brightness-95"
                  title="点击查看通知详情"
                  @click.stop="openPortalNotice(n.id)"
                >
                  {{ n.title }}
                </div>
              </div>
            </template>
          </div>
        </div>
      </div>
    </SpotlightCard>

    <!-- 右侧：手账式当日任务面板 -->
    <SpotlightCard :interactive="false" class="w-[376px] flex-none overflow-hidden rounded-[26px]">
      <div class="flex h-full flex-col">
        <div class="border-b border-line p-5">
          <div class="flex items-center justify-between">
            <div class="flex items-baseline gap-3">
              <span class="tnum bg-gradient-to-br from-accent to-[#06b6d4] bg-clip-text text-[38px] font-bold leading-none text-transparent">
                {{ selectedParts.dayNum }}
              </span>
              <div>
                <div class="text-[13.5px] font-semibold text-ink">{{ selectedParts.ym }}</div>
                <div class="text-[12px] text-ink-3">{{ selectedParts.weekday }}</div>
              </div>
            </div>

            <!-- SVG 当日完成度渐变圆环 -->
            <div class="relative flex h-12 w-12 items-center justify-center">
              <svg class="h-full w-full -rotate-90" viewBox="0 0 44 44">
                <defs>
                  <linearGradient id="dayRingGrad" x1="0%" y1="0%" x2="100%" y2="100%">
                    <stop offset="0%" stop-color="#22d3ee" />
                    <stop offset="100%" stop-color="#10b981" />
                  </linearGradient>
                </defs>
                <circle cx="22" cy="22" r="18" fill="none" stroke="var(--border2)" stroke-width="4" />
                <circle
                  cx="22"
                  cy="22"
                  r="18"
                  fill="none"
                  stroke="url(#dayRingGrad)"
                  stroke-width="4"
                  stroke-linecap="round"
                  :stroke-dasharray="2 * Math.PI * 18"
                  :stroke-dashoffset="dayRingOffset"
                  class="transition-all duration-500"
                />
              </svg>
              <span class="tnum absolute text-[10.5px] font-bold text-ink">
                {{ dayDoneCount }}/{{ selectedTasks.length }}
              </span>
            </div>
          </div>

          <!-- 渐进式快速记事 -->
          <form class="mt-4 space-y-2.5" @submit.prevent="addTaskUnderSelectedDate">
            <input
              v-model="newTask.title"
              type="text"
              class="field"
              placeholder="+ 在这一天写下新任务，按回车保存…"
              @focus="composerOpen = true"
            />
            <div v-if="composerOpen || newTask.title" class="fade-in space-y-2">
              <div class="flex flex-wrap items-center gap-1.5">
                <input
                  v-model="newTask.due_time"
                  type="time"
                  class="rounded-xl border border-line bg-surface-2 px-2.5 py-1 text-[11.5px] outline-none focus:border-accent"
                />
                <select
                  v-model="newTask.category"
                  class="rounded-xl border border-line bg-surface-2 px-2.5 py-1 text-[11.5px] outline-none focus:border-accent"
                >
                  <option v-for="c in CATEGORIES" :key="c" :value="c">{{ c }}</option>
                </select>
                <button
                  type="button"
                  class="rounded-xl px-2.5 py-1 text-[11.5px] font-medium transition"
                  :class="
                    newTask.priority === 'high'
                      ? 'bg-urgent-soft text-urgent'
                      : 'bg-surface-2 text-ink-3 hover:text-ink'
                  "
                  @click="newTask.priority = newTask.priority === 'high' ? 'normal' : 'high'"
                >
                  {{ newTask.priority === 'high' ? '★ 重要' : '☆ 普通' }}
                </button>
                <button type="submit" class="btn-primary ml-auto !py-1 !text-[12px]" :disabled="saving">
                  写入
                </button>
              </div>
            </div>
          </form>
        </div>

        <div class="flex-1 space-y-4 overflow-y-auto p-5">
          <div>
            <div class="mb-2.5 flex items-center justify-between text-[12px] font-semibold text-ink-2">
              <span>当日任务</span>
              <span class="tnum text-ink-3">{{ selectedTasks.length }}</span>
            </div>

            <div
              v-if="!selectedTasks.length"
              class="rounded-2xl border border-dashed border-line px-4 py-6 text-center text-[12.5px] text-ink-3"
            >
              这一天很轻松，可以在上方记一笔新任务
            </div>

            <TransitionGroup name="spring-list" tag="div" class="space-y-2">
              <div
                v-for="t in selectedTasks"
                :key="t.id"
                draggable="true"
                class="group cursor-grab rounded-2xl border border-line bg-surface-2 p-3 transition hover:border-line-2 active:cursor-grabbing"
                title="可拖拽到左侧日历格改期"
                @dragstart="onDragTaskStart($event, t)"
                @dragend="onDragEnd"
              >
                <div class="flex items-start gap-2.5">
                  <button
                    type="button"
                    class="mt-0.5 flex h-5 w-5 flex-none items-center justify-center rounded-full border-2 transition-all active:scale-90"
                    :class="
                      t.status === 'done'
                        ? 'border-ok bg-ok text-white'
                        : 'border-line-2 bg-surface hover:border-accent'
                    "
                    @click="toggleTask(t)"
                  >
                    <svg
                      v-if="t.status === 'done'"
                      class="h-3 w-3"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="3"
                    >
                      <polyline points="20 6 9 17 4 12" />
                    </svg>
                  </button>

                  <div class="min-w-0 flex-1">
                    <div class="flex flex-wrap items-center gap-1.5">
                      <span
                        class="text-[13.5px] font-medium transition"
                        :class="t.status === 'done' ? 'text-ink-3 line-through' : 'text-ink'"
                      >
                        {{ t.title }}
                      </span>
                      <span v-if="t.priority === 'high'" class="chip bg-urgent-soft text-urgent">优先</span>
                    </div>

                    <div class="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-ink-3">
                      <span class="chip bg-surface-3 text-ink-2">{{ t.category }}</span>
                      <span v-if="t.due_time" class="tnum">{{ t.due_time }}</span>
                      <span v-if="t.source_type === 'capture'" class="chip bg-cat-teal-soft text-cat-teal">
                        信息截取
                      </span>
                      <span v-else-if="t.source_type === 'notice'" class="chip bg-cat-amber-soft text-cat-amber">
                        公文通转入
                      </span>
                    </div>

                    <p
                      v-if="t.description"
                      class="mt-1.5 whitespace-pre-wrap text-[12px] leading-relaxed text-ink-2"
                    >
                      {{ t.description }}
                    </p>

                    <div v-if="t.image_paths?.length" class="mt-2 flex flex-wrap gap-1.5">
                      <img
                        v-for="img in t.image_paths"
                        :key="img"
                        :src="`/api/captures/media/${img}`"
                        class="h-14 cursor-pointer rounded-xl border border-line object-cover"
                        alt="任务截图"
                        @click="previewImage = `/api/captures/media/${img}`"
                      />
                    </div>
                  </div>

                  <button
                    class="flex h-6 w-6 flex-none items-center justify-center rounded-full text-ink-3 opacity-0 transition hover:bg-urgent-soft hover:text-urgent group-hover:opacity-100"
                    title="删除"
                    @click="deleteTask(t)"
                  >
                    ✕
                  </button>
                </div>
              </div>
            </TransitionGroup>
          </div>

          <div v-if="selectedPortalNotices.length">
            <div class="mb-2 text-[12px] font-semibold text-ink-2">
              公文通截止 ({{ selectedPortalNotices.length }})
            </div>
            <div class="space-y-2">
              <div
                v-for="n in selectedPortalNotices"
                :key="n.id"
                class="cursor-pointer rounded-2xl border-l-[3px] border-cat-amber bg-cat-amber-soft p-3 transition hover:-translate-y-0.5"
                @click="openPortalNotice(n.id)"
              >
                <div class="text-[11px] font-semibold text-cat-amber">
                  {{ n.ai_category || n.site_category || '公文通' }}
                  <span v-if="n.department">· {{ n.department }}</span>
                </div>
                <div class="mt-1 text-[13px] font-medium text-ink">{{ n.title }}</div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </SpotlightCard>

    <div
      v-if="previewImage"
      class="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-6 backdrop-blur-md"
      @click="previewImage = ''"
    >
      <img :src="previewImage" class="max-h-[88vh] max-w-[90vw] rounded-2xl shadow-2xl" alt="原图" />
    </div>
  </div>
</template>
