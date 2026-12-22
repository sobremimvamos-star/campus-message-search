import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import * as api from '@/api/sources'

/** 信息源与健康看板。 */
export const useSourcesStore = defineStore('sources', () => {
  const items = ref([])
  const dashboard = ref(null)
  const logs = ref([])
  const loading = ref(false)
  const error = ref('')

  const needsAttention = computed(() => dashboard.value?.needs_attention || 0)
  const needsUserAction = computed(() => dashboard.value?.needs_user_action || 0)

  async function load() {
    loading.value = true
    error.value = ''
    try {
      const [list, dash] = await Promise.all([api.listSources(), api.getDashboard()])
      items.value = list
      dashboard.value = dash
    } catch (e) {
      error.value = e.message
    } finally {
      loading.value = false
    }
  }

  async function loadLogs(sourceId, limit = 30) {
    try {
      logs.value = await api.getSourceLogs(sourceId, limit)
    } catch (e) {
      error.value = e.message
      logs.value = []
    }
    return logs.value
  }

  async function save(source) {
    const body = {
      name: source.name,
      url: source.url,
      fetcher: source.fetcher,
      parser: source.parser,
      requires_login: source.requires_login,
      sync_interval: source.sync_interval,
      page_interval: source.page_interval,
      config: source.config || {},
    }
    const saved = source.id
      ? await api.updateSource(source.id, body)
      : await api.createSource(body)
    await load()
    return saved
  }

  async function update(id, fields) {
    const saved = await api.updateSource(id, fields)
    await load()
    return saved
  }

  async function remove(id) {
    await api.deleteSource(id)
    await load()
  }

  return {
    items,
    dashboard,
    logs,
    loading,
    error,
    needsAttention,
    needsUserAction,
    load,
    loadLogs,
    save,
    update,
    remove,
  }
})
