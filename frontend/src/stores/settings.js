import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import * as api from '@/api/system'

const THEME_KEY = 'theme'
const VISUAL_PRESET_KEY = 'visual_preset'
export const VISUAL_PRESETS = [
  { key: 'nebula', label: '星河极光', desc: '斜向银河、闪烁星辰、星座与流星' },
  { key: 'matrix', label: '量子星座', desc: '全息星盘轨道与高密度星座网络' },
  { key: 'aurora', label: '流星苍穹', desc: '极光丝带幕布与高频流星划空' },
  { key: 'minimal', label: '静谧专注', desc: '纯净点阵与柔光无动态粒子' },
]

/**
 * 设置 + 主题。
 *
 * ⚠️ 主题有两个存放处，各司其职，不要合并：
 *   · localStorage —— 唯一真源。index.html 里的内联脚本要在首帧之前
 *     读到它，不可能等一个异步请求，否则会闪白一下。
 *   · 后端 settings.theme —— 顺带写入，让「导出配置」带上主题偏好。
 *     读的时候以 localStorage 为准。
 */
export const useSettingsStore = defineStore('settings', () => {
  const values = ref({})
  const loading = ref(false)
  const saving = ref(false)
  const error = ref('')
  const message = ref('')

  const theme = ref(localStorage.getItem(THEME_KEY) || 'auto')
  const isDark = ref(document.documentElement.classList.contains('dark'))
  const visualPreset = ref(localStorage.getItem(VISUAL_PRESET_KEY) || 'nebula')

  const llmConfigured = computed(() => Boolean(values.value.llm_base_url && values.value.llm_model))

  // -------------------------------------------------------------------
  // 主题
  // -------------------------------------------------------------------
  function applyTheme(mode) {
    const el = document.documentElement
    const dark =
      mode === 'dark' ||
      (mode === 'auto' &&
        window.matchMedia('(prefers-color-scheme: dark)').matches)
    el.classList.toggle('dark', dark)
    isDark.value = dark
  }

  function setVisualPreset(preset) {
    visualPreset.value = preset
    localStorage.setItem(VISUAL_PRESET_KEY, preset)
  }

  function setTheme(mode) {
    theme.value = mode
    localStorage.setItem(THEME_KEY, mode)
    applyTheme(mode)
    // 顺带同步到后端设置（失败不影响界面，只是个偏好备份）
    api.updateSettings({ theme: mode }).catch(() => {})
  }

  /** 跟随系统时，系统主题变了要跟着变。 */
  function watchSystemTheme() {
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = () => {
      if (theme.value === 'auto') applyTheme('auto')
    }
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }

  // -------------------------------------------------------------------
  // 设置读写
  // -------------------------------------------------------------------
  async function load() {
    loading.value = true
    error.value = ''
    try {
      values.value = await api.getSettings()
    } catch (e) {
      error.value = e.message
    } finally {
      loading.value = false
    }
  }

  async function save(patch) {
    saving.value = true
    error.value = ''
    message.value = ''
    try {
      const res = await api.updateSettings(patch)
      values.value = res.settings || values.value
      message.value = res.message || '已保存'
      return true
    } catch (e) {
      error.value = e.message
      return false
    } finally {
      saving.value = false
    }
  }

  async function reset() {
    const res = await api.resetSettings()
    await load()
    message.value = res.message
  }

  return {
    values,
    loading,
    saving,
    error,
    message,
    theme,
    isDark,
    visualPreset,
    llmConfigured,
    applyTheme,
    setTheme,
    setVisualPreset,
    watchSystemTheme,
    load,
    save,
    reset,
  }
})
