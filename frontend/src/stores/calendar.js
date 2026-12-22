import { ref } from 'vue'
import { defineStore } from 'pinia'
import * as api from '@/api/calendar'

/** 本地 YYYY-MM-DD，避免 toISOString() 转 UTC 导致的跨天偏移。 */
export function localDateStr(d = new Date()) {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

export function localMonthStr(d = new Date()) {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  return `${y}-${m}`
}

export const useCalendarStore = defineStore('calendar', () => {
  const month = ref(localMonthStr())
  const selectedDate = ref(localDateStr())
  const tasks = ref([])
  const portalNotices = ref([])
  const loading = ref(false)

  async function loadMonth(targetMonth = month.value) {
    month.value = targetMonth
    loading.value = true
    try {
      const res = await api.getCalendarOverview({ month: targetMonth })
      tasks.value = res.tasks || []
      portalNotices.value = res.portal_notices || []
    } finally {
      loading.value = false
    }
  }

  async function createTask(payload) {
    const res = await api.createCalendarTask(payload)
    await loadMonth(month.value)
    return res.task
  }

  async function updateTask(id, fields) {
    const res = await api.updateCalendarTask(id, fields)
    await loadMonth(month.value)
    return res.task
  }

  async function toggleDone(task) {
    const nextStatus = task.status === 'done' ? 'todo' : 'done'
    return updateTask(task.id, { status: nextStatus })
  }

  async function removeTask(id) {
    await api.deleteCalendarTask(id)
    await loadMonth(month.value)
  }

  return {
    month,
    selectedDate,
    tasks,
    portalNotices,
    loading,
    loadMonth,
    createTask,
    updateTask,
    toggleDone,
    removeTask,
  }
})
