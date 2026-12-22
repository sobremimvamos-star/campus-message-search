<script setup>
/**
 * Raycast / Linear 风格全局指令面板 (Ctrl + K)。
 *
 * 支持：
 *   · 键盘 ↑/↓ 选定，Enter 执行，Esc 关闭
 *   · 瞬间跳转页面、开关信息截取、切换主题、同步公文通
 *   · 直接输入 "+ 任务名" 一键写入今天的日历
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { exportCalendarIcsUrl } from '@/api/calendar'
import { localDateStr, useCalendarStore } from '@/stores/calendar'
import { useCapturesStore } from '@/stores/captures'
import { useNoticesStore, VIEW_ALL, VIEW_DUE, VIEW_UNREAD } from '@/stores/notices'
import { useSettingsStore, VISUAL_PRESETS } from '@/stores/settings'
import { useSystemStore } from '@/stores/system'
import { useUiStore } from '@/stores/ui'

const props = defineProps({
  open: { type: Boolean, default: false },
})
const emit = defineEmits(['close'])

const router = useRouter()
const calendar = useCalendarStore()
const captures = useCapturesStore()
const notices = useNoticesStore()
const settings = useSettingsStore()
const system = useSystemStore()
const ui = useUiStore()

const query = ref('')
const activeIdx = ref(0)
const inputEl = ref(null)

const commands = computed(() => {
  const q = query.value.trim()
  const base = []

  // 输入 "+ 任务内容" 时在最顶置快捷创建今日任务
  if (q.startsWith('+') || q.startsWith('＋')) {
    const taskTitle = q.slice(1).trim() || '新建今日任务'
    base.push({
      id: 'quick-cal-today',
      group: '快捷创建',
      label: `写入今日日历：${taskTitle}`,
      hint: localDateStr(),
      run: async () => {
        await calendar.createTask({ title: taskTitle, task_date: localDateStr() })
        ui.success(`已添加到今日日历 (${localDateStr()})`)
        router.push({ name: 'calendar' })
      },
    })
  }

  const staticCmds = [
    {
      id: 'nav-inbox',
      group: '视图导航',
      label: '打开公文通收件箱',
      hint: `${notices.stats.unread || 0} 未读`,
      run: () => {
        notices.setView(VIEW_ALL)
        router.push({ name: 'inbox' })
      },
    },
    {
      id: 'nav-inbox-unread',
      group: '视图导航',
      label: '只看未读通知',
      hint: `${notices.stats.unread || 0} 条`,
      run: () => {
        router.push({ name: 'inbox' })
        notices.setView(VIEW_UNREAD)
      },
    },
    {
      id: 'nav-inbox-due',
      group: '视图导航',
      label: '查看即将截止的通知',
      hint: `${notices.stats.due_soon || 0} 条`,
      run: () => {
        router.push({ name: 'inbox' })
        notices.setView(VIEW_DUE)
      },
    },
    {
      id: 'nav-captures',
      group: '视图导航',
      label: '打开信息截取 · 待分配任务池',
      hint: `${captures.pendingCount} 待分配`,
      run: () => router.push({ name: 'captures' }),
    },
    {
      id: 'nav-calendar',
      group: '视图导航',
      label: '打开日历日程工作台',
      hint: localDateStr(),
      run: () => router.push({ name: 'calendar' }),
    },
    {
      id: 'toggle-capture',
      group: '快捷动作',
      label: captures.enabled ? '关闭全局信息截取模式' : '开启全局信息截取模式',
      hint: captures.enabled ? '正在监听' : '已暂停',
      run: async () => {
        const snap = await captures.setEnabled(!captures.enabled)
        ui.info(snap.message || (snap.enabled ? '已开启信息截取' : '已关闭信息截取'))
      },
    },
    {
      id: 'sync-now',
      group: '快捷动作',
      label: '立即同步深技大公文通',
      hint: '后台抓取',
      run: async () => {
        const res = await system.syncNow()
        ui.info(res.status === 'busy' ? '已有同步任务在运行' : '已触发同步')
      },
    },
    {
      id: 'theme-light',
      group: '外观切换',
      label: '切换到浅色工作室主题',
      hint: 'Light',
      run: () => settings.setTheme('light'),
    },
    {
      id: 'theme-dark',
      group: '外观切换',
      label: '切换到深色黑曜石主题',
      hint: 'Dark',
      run: () => settings.setTheme('dark'),
    },
    ...VISUAL_PRESETS.map((p) => ({
      id: `vibe-${p.key}`,
      group: '氛围特效',
      label: `背景氛围：${p.label}`,
      hint: p.desc,
      run: () => {
        settings.setVisualPreset(p.key)
        window.dispatchEvent(new CustomEvent('campus:burst'))
      },
    })),
    {
      id: 'nav-health',
      group: '系统工具',
      label: '源健康诊断看板',
      hint: 'Health',
      run: () => router.push({ name: 'health' }),
    },
    {
      id: 'nav-import',
      group: '系统工具',
      label: '手动粘贴导入网页/文本',
      hint: 'Import',
      run: () => router.push({ name: 'import' }),
    },
    {
      id: 'export-ics',
      group: '数据工具',
      label: '导出全部日程为 .ics 日历文件',
      hint: 'iCalendar',
      run: () => {
        const a = document.createElement('a')
        a.href = exportCalendarIcsUrl({ includeNotices: true })
        a.download = 'campus-schedule.ics'
        document.body.appendChild(a)
        a.click()
        a.remove()
        ui.success('已导出 .ics 日历文件')
      },
    },
    {
      id: 'backup-db',
      group: '数据工具',
      label: '导出完整 .db 数据库备份',
      hint: 'SQLite',
      run: () => {
        const a = document.createElement('a')
        a.href = '/api/settings/backup.db'
        a.download = 'campus-backup.db'
        document.body.appendChild(a)
        a.click()
        a.remove()
        ui.success('已导出 .db 备份')
      },
    },
    {
      id: 'nav-settings',
      group: '系统工具',
      label: '大模型与偏好设置',
      hint: 'Settings',
      run: () => router.push({ name: 'settings' }),
    },
  ]

  const lower = q.toLowerCase()
  const matched = q && !q.startsWith('+') && !q.startsWith('＋')
    ? staticCmds.filter(
        (c) =>
          c.label.toLowerCase().includes(lower) ||
          c.group.toLowerCase().includes(lower) ||
          c.hint.toLowerCase().includes(lower)
      )
    : staticCmds

  const combined = [...base, ...matched]

  // 如果输入了普通关键词，追加一项“在收件箱搜索此词”
  if (q && !q.startsWith('+') && !q.startsWith('＋')) {
    combined.push({
      id: 'search-notices',
      group: '全文检索',
      label: `在收件箱中搜索「${q}」`,
      hint: 'Enter',
      run: () => {
        router.push({ name: 'inbox' })
        notices.setSearch(q)
      },
    })
  }
  return combined
})

watch(
  () => props.open,
  async (val) => {
    if (val) {
      query.value = ''
      activeIdx.value = 0
      await nextTick()
      inputEl.value?.focus()
    }
  }
)

watch(commands, (list) => {
  if (activeIdx.value >= list.length) {
    activeIdx.value = Math.max(0, list.length - 1)
  }
})

async function runItem(item) {
  if (!item) return
  emit('close')
  await item.run()
}

function onKeydown(e) {
  if (!props.open) return
  if (e.key === 'Escape') {
    e.preventDefault()
    emit('close')
  } else if (e.key === 'ArrowDown') {
    e.preventDefault()
    if (commands.value.length) activeIdx.value = (activeIdx.value + 1) % commands.value.length
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    if (commands.value.length)
      activeIdx.value = (activeIdx.value - 1 + commands.value.length) % commands.value.length
  } else if (e.key === 'Enter') {
    e.preventDefault()
    runItem(commands.value[activeIdx.value])
  }
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <transition name="palette">
    <div
      v-if="open"
      class="fixed inset-0 z-50 flex items-start justify-center bg-black/45 px-4 pt-[14vh] backdrop-blur-[3px]"
      @click.self="emit('close')"
    >
      <div
        class="studio-card w-full max-w-[560px] overflow-hidden rounded-xl shadow-drawer"
      >
        <div class="flex items-center gap-2.5 border-b border-line px-4 py-3">
          <svg class="h-4 w-4 flex-none text-ink-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <circle cx="11" cy="11" r="8" />
            <line x1="21" y1="21" x2="16.65" y2="16.65" />
          </svg>
          <input
            ref="inputEl"
            v-model="query"
            type="text"
            class="min-w-0 flex-1 bg-transparent text-[14px] text-ink outline-none placeholder:text-ink-3"
            placeholder="输入命令、搜索通知，或输入「+ 任务内容」快速记入今日日历…"
          />
          <span class="kbd">ESC</span>
        </div>

        <div class="max-h-[340px] overflow-y-auto p-1.5">
          <div
            v-if="!commands.length"
            class="py-8 text-center text-[12.5px] text-ink-3"
          >
            没有匹配的指令
          </div>

          <button
            v-for="(cmd, idx) in commands"
            :key="cmd.id"
            class="flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left transition-colors"
            :class="
              idx === activeIdx
                ? 'bg-accent-soft text-accent-text'
                : 'text-ink hover:bg-surface-2'
            "
            @mouseenter="activeIdx = idx"
            @click="runItem(cmd)"
          >
            <span class="w-16 flex-none text-[11px] font-medium text-ink-3">{{ cmd.group }}</span>
            <span class="min-w-0 flex-1 truncate text-[13px] font-medium">{{ cmd.label }}</span>
            <span class="tnum text-[11.5px] text-ink-3">{{ cmd.hint }}</span>
          </button>
        </div>

        <div class="flex items-center justify-between border-t border-line bg-surface-2 px-4 py-2 text-[11px] text-ink-3">
          <span>↑↓ 选择 · Enter 执行</span>
          <span>提示：输入 <code class="font-mono text-ink-2">+ 晚上交实验报告</code> 秒建今日任务</span>
        </div>
      </div>
    </div>
  </transition>
</template>

<style scoped>
.palette-enter-active,
.palette-leave-active {
  transition: opacity 140ms ease;
}
.palette-enter-from,
.palette-leave-to {
  opacity: 0;
}
</style>
