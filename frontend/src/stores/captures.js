import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import * as api from '@/api/captures'
import * as wechatApi from '@/api/wechat'
import { useCalendarStore } from '@/stores/calendar'

export const useCapturesStore = defineStore('captures', () => {
  const items = ref([])
  const statusFilter = ref('pending')
  const pendingCount = ref(0)
  const watcher = ref({
    enabled: false,
    desktop_attached: false,
    last_captured_at: '',
    last_message: '',
  })
  const loading = ref(false)
  let pollTimer = null

  const enabled = computed(() => Boolean(watcher.value.enabled))

  async function load(status = statusFilter.value) {
    statusFilter.value = status
    loading.value = true
    try {
      const res = await api.listCaptures(status)
      items.value = res.items || []
      pendingCount.value = res.pending_count ?? 0
      if (res.watcher) {
        watcher.value = res.watcher
      }
    } finally {
      loading.value = false
    }
  }

  async function refreshStatus() {
    try {
      const snap = await api.getWatcherStatus()
      const prevCount = pendingCount.value
      watcher.value = snap
      pendingCount.value = snap.pending_count ?? pendingCount.value
      // 有新任务进来且当前在看 pending 时自动刷新列表
      if (snap.pending_count !== prevCount && statusFilter.value === 'pending') {
        const res = await api.listCaptures('pending')
        items.value = res.items || []
      }
    } catch {
      // 静默容错
    }
  }

  async function setEnabled(value) {
    const snap = await api.toggleWatcher(value)
    watcher.value = snap
    pendingCount.value = snap.pending_count ?? pendingCount.value
    return snap
  }

  async function captureText(rawText) {
    const res = await api.ingestText(rawText)
    await load('pending')
    return res
  }

  async function captureImage(base64Str) {
    const res = await api.ingestImageBase64(base64Str)
    await load('pending')
    return res
  }

  async function updateItem(id, fields) {
    const res = await api.updateCapture(id, fields)
    await load(statusFilter.value)
    return res.item
  }

  async function retract(id) {
    const res = await api.retractCapture(id)
    pendingCount.value = res.pending_count ?? pendingCount.value
    await load(statusFilter.value)
    return res.item
  }

  async function restore(id) {
    const res = await api.restoreCapture(id)
    pendingCount.value = res.pending_count ?? pendingCount.value
    await load(statusFilter.value)
    return res.item
  }

  async function reocr(id) {
    const res = await api.reocrCapture(id)
    await load(statusFilter.value)
    return res.item
  }

  async function refine(id) {
    const res = await api.refineCapture(id)
    await load(statusFilter.value)
    return res.item
  }

  async function merge(payload) {
    const res = await api.mergeCaptures(payload)
    pendingCount.value = res.pending_count ?? pendingCount.value
    await load('pending')
    return res.item
  }

  async function assign(id, payload) {
    const res = await api.assignCapture(id, payload)
    pendingCount.value = res.pending_count ?? pendingCount.value
    await load(statusFilter.value)
    return res
  }

  async function ingestWechatChat(payload) {
    const res = await wechatApi.ingestChat(payload)
    pendingCount.value = res.pending_count ?? pendingCount.value
    await load('pending')
    if ((res.assigned_count || 0) > 0) {
      const cal = useCalendarStore()
      await cal.loadMonth(cal.month)
    }
    return res
  }

  function startWatchingPoll() {
    stopWatchingPoll()
    pollTimer = setInterval(() => {
      refreshStatus()
    }, 2200)
  }

  function stopWatchingPoll() {
    if (pollTimer) {
      clearInterval(pollTimer)
      pollTimer = null
    }
  }

  return {
    items,
    statusFilter,
    pendingCount,
    watcher,
    loading,
    enabled,
    load,
    refreshStatus,
    setEnabled,
    captureText,
    captureImage,
    updateItem,
    retract,
    restore,
    reocr,
    refine,
    merge,
    assign,
    ingestWechatChat,
    startWatchingPoll,
    stopWatchingPoll,
  }
})
