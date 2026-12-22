import { ref } from 'vue'
import { defineStore } from 'pinia'

let seq = 0

/**
 * 轻量提示条。
 *
 * 为什么不用 window.alert：它会阻塞渲染线程，而且打断用户 ——
 * 本项目的第一原则是「无干扰」（抓取全程后台运行，不弹窗、不抢焦点）。
 * 所以提示一律是右下角自动消失的小条。
 */
export const useUiStore = defineStore('ui', () => {
  const toasts = ref([])

  function toast(message, type = 'info', timeout = 3600) {
    const id = ++seq
    toasts.value.push({ id, message, type })
    if (timeout) setTimeout(() => dismiss(id), timeout)
    return id
  }

  function dismiss(id) {
    toasts.value = toasts.value.filter((t) => t.id !== id)
  }

  return {
    toasts,
    toast,
    dismiss,
    info: (m, t) => toast(m, 'info', t),
    success: (m, t) => toast(m, 'success', t),
    warn: (m, t) => toast(m, 'warn', t),
    error: (m, t = 6000) => toast(m, 'error', t),
  }
})
