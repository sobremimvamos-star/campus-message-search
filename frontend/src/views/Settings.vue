<script setup>
/**
 * 设置页。
 *
 * 安全要点（与 backend/api/settings.py 配套）：
 *   · API Key 读回来的是掩码，输入框默认**留空**，占位符显示掩码
 *   · 用户不改就不提交这个字段 —— 否则会把真 Key 覆盖成星号
 *   · 页面上任何地方都不回显明文 Key
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import * as aiApi from '@/api/ai'
import * as sysApi from '@/api/system'
import * as wechatApi from '@/api/wechat'
import { useAssistantStore } from '@/stores/assistant'
import { useSettingsStore, VISUAL_PRESETS } from '@/stores/settings'
import { useSystemStore } from '@/stores/system'
import { useUiStore } from '@/stores/ui'

const assistant = useAssistantStore()
const settings = useSettingsStore()
const system = useSystemStore()
const ui = useUiStore()

const LLM_PRESETS = [
  { name: 'DeepSeek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat' },
  { name: '硅基流动', base_url: 'https://api.siliconflow.cn/v1', model: '' },
  { name: '通义千问', base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-plus' },
  { name: '智谱 GLM', base_url: 'https://open.bigmodel.cn/api/paas/v4', model: 'glm-4-flash' },
  { name: 'Kimi', base_url: 'https://api.moonshot.cn/v1', model: 'moonshot-v1-8k' },
  { name: '本地 Ollama', base_url: 'http://127.0.0.1:11434/v1', model: 'qwen2.5:7b', local: true },
]

function applyLlmPreset(p) {
  values.value.llm_base_url = p.base_url
  if (p.model) values.value.llm_model = p.model
  fetchedModels.value = []
  modelsStatus.value = null
  if (p.local && !MASKED.value && !apiKeyInput.value.trim()) {
    apiKeyInput.value = 'ollama'
  }
  ui.info(
    p.local
      ? `已填入本地 ${p.name}，可直接测试连接`
      : p.model
        ? `已填入 ${p.name} 地址与模型，请粘贴 API Key`
        : `已填入 ${p.name} 地址，填好 Key 后点「获取模型」选择`
  )
}

const apiKeyInput = ref('')
const testing = ref(false)
const fetchingModels = ref(false)
const fetchedModels = ref([])
const modelsStatus = ref(null)
const reanalyzing = ref(false)
const testResult = ref(null)
const preferences = ref([])
const prompts = ref({ current: '', versions: [] })
const dbInfo = ref(null)
const checkingUpdate = ref(false)
const updateResult = ref(null)

async function saveAndCheckUpdate() {
  checkingUpdate.value = true
  try {
    await settings.save({
      update_repo: (values.value.update_repo || '').trim(),
      update_check_enabled: values.value.update_check_enabled !== '0' && values.value.update_check_enabled !== false,
    })
    const res = await system.checkForUpdates({
      force: true,
      repo: (values.value.update_repo || '').trim(),
    })
    updateResult.value = res
    if (res?.has_update) {
      ui.info(res.message)
    } else if (res?.status === 'ok') {
      ui.success(res.message)
    } else if (res?.message) {
      ui.info(res.message)
    }
  } finally {
    checkingUpdate.value = false
  }
}

const values = computed(() => settings.values)

const MASKED = computed(() => values.value.llm_api_key || '')

// ---------------------------------------------------------------------
// 保存
// ---------------------------------------------------------------------
async function saveLlm() {
  const patch = {
    llm_base_url: values.value.llm_base_url || '',
    llm_model: values.value.llm_model || '',
    llm_timeout: Number(values.value.llm_timeout) || 60,
  }
  // 只在用户真的输入了新 Key 时才提交 —— 见文件头的安全要点
  if (apiKeyInput.value.trim()) patch.llm_api_key = apiKeyInput.value.trim()

  const ok = await settings.save(patch)
  if (!ok) {
    ui.error(settings.error)
    return
  }

  apiKeyInput.value = ''
  testResult.value = null
  ui.success('大模型配置已保存')
  await Promise.all([system.refresh(), assistant.loadStatus()])

  /*
   * ⚠️ 配好 Key 之后最容易困惑的地方：为什么已有的通知没变化？
   *
   * 因为已经分析过的通知不会自动重跑（`ai_status='done'` 就跳过）。
   * 用户填完 Key、等半天、发现摘要还是旧的，会以为配置没生效。
   *
   * 所以保存成功后**主动问一句**。这不是打扰 —— 它紧跟着用户
   * 刚刚主动做的一件事，而且问的正是他接下来大概率想做的事。
   */
  if (system.llmConfigured && system.noticeTotal > 0) {
    const yes = window.confirm(
      '大模型已配置生效。\n\n' +
        '要用它重新分析已有的通知吗？\n' +
        `（共 ${system.noticeTotal} 条，之前用规则引擎生成的结果会被覆盖）\n\n` +
        '分析在后台进行，可以继续用其他功能。'
    )
    if (yes) await reanalyzeAll(true)
  }
}

async function saveCollection() {
  const ok = await settings.save({
    sync_interval_minutes: Number(values.value.sync_interval_minutes),
    page_interval_seconds: Number(values.value.page_interval_seconds),
    max_pages_per_sync: Number(values.value.max_pages_per_sync),
    initial_backfill_pages: Number(values.value.initial_backfill_pages),
  })
  if (ok) {
    ui.success('采集设置已保存')
    system.refresh()
  } else {
    ui.error(settings.error)
  }
}

async function fetchModels() {
  fetchingModels.value = true
  modelsStatus.value = null
  try {
    const payload = {}
    if (values.value.llm_base_url) payload.base_url = values.value.llm_base_url.trim()
    if (apiKeyInput.value.trim()) payload.api_key = apiKeyInput.value.trim()

    const res = await aiApi.listLlmModels(Object.keys(payload).length ? payload : null)
    modelsStatus.value = res
    if (res.ok) {
      fetchedModels.value = res.models || []
      if (res.base_url && res.base_url !== values.value.llm_base_url) {
        values.value.llm_base_url = res.base_url
      }
      if (!values.value.llm_model && fetchedModels.value.length) {
        values.value.llm_model = fetchedModels.value[0]
      }
      ui.success(res.message || `已获取 ${fetchedModels.value.length} 个模型`)
    } else {
      fetchedModels.value = []
      ui.error(res.message || '获取模型列表失败')
    }
  } catch (e) {
    fetchedModels.value = []
    modelsStatus.value = { ok: false, message: e.message }
  } finally {
    fetchingModels.value = false
  }
}

async function testConnection() {
  testing.value = true
  testResult.value = null
  try {
    const payload = {}
    if (values.value.llm_base_url) payload.base_url = values.value.llm_base_url
    if (values.value.llm_model) payload.model = values.value.llm_model
    if (apiKeyInput.value.trim()) payload.api_key = apiKeyInput.value.trim()

    testResult.value = await aiApi.testLlm(
      Object.keys(payload).length ? payload : null
    )
  } catch (e) {
    testResult.value = { ok: false, message: e.message }
  } finally {
    testing.value = false
  }
}

/**
 * 用当前配置重新分析全部通知（含已分析过的）。
 *
 * 配好 Key 之后的必要一步：已经分析过的通知不会自动重跑，
 * 不点这个按钮，界面上的摘要还是规则引擎的旧结果。
 *
 * @param {boolean} skipConfirm 调用方已经问过了（如保存 Key 后的主动询问）
 */
async function reanalyzeAll(skipConfirm = false) {
  if (
    !skipConfirm &&
    !window.confirm(
      '用当前大模型配置重新分析全部通知？\n\n' +
        '之前用规则引擎生成的结果会被覆盖。\n' +
        '分析在后台进行，可以继续用其他功能。'
    )
  ) {
    return
  }

  reanalyzing.value = true
  try {
    const res = await aiApi.analyzePending(500, true)
    if (res.queued) {
      ui.success(`${res.message}，稍等片刻就能看到新结果`)
      system.refresh()
    } else {
      ui.info(res.message)
    }
  } catch (e) {
    ui.error(`排队失败：${e.message}`)
  } finally {
    reanalyzing.value = false
  }
}

// ---------------------------------------------------------------------
// 偏好规则 / 提示词
// ---------------------------------------------------------------------
async function loadPreferences() {
  try {
    const res = await aiApi.listPreferences()
    preferences.value = res.rules || []
  } catch {
    preferences.value = []
  }
}

async function removePreference(id) {
  try {
    await aiApi.deletePreference(id)
    await loadPreferences()
    ui.success('已删除该偏好规则')
  } catch (e) {
    ui.error(`删除失败：${e.message}`)
  }
}

async function loadPrompts() {
  try {
    prompts.value = await aiApi.listPrompts()
  } catch {
    /* 提示词目录不存在时忽略 */
  }
}

async function selectPrompt(version) {
  try {
    await aiApi.selectPrompt(version)
    await loadPrompts()
    ui.success(`已切换到提示词 ${version}`)
  } catch (e) {
    ui.error(`切换失败：${e.message}`)
  }
}

// ---------------------------------------------------------------------
// 数据
// ---------------------------------------------------------------------
async function loadDbInfo() {
  try {
    dbInfo.value = await sysApi.getDbInfo()
  } catch {
    /* ignore */
  }
}

async function resetAll() {
  if (!window.confirm('恢复默认设置？\nAPI Key 会被保留，通知数据不受影响。')) return
  await settings.reset()
  ui.success('已恢复默认设置')
  await system.refresh()
}

function exportData() {
  window.open('/api/settings/export?limit=1000&include_content=true', '_blank')
}

function downloadDbBackup() {
  const a = document.createElement('a')
  a.href = '/api/settings/backup.db'
  a.download = 'campus-backup.db'
  document.body.appendChild(a)
  a.click()
  a.remove()
  ui.success('已生成完整 .db 数据库备份')
}

const dbFileInput = ref(null)
const dbImporting = ref(false)

async function handleDbFileSelect(e) {
  const file = e.target?.files?.[0]
  if (e.target) e.target.value = ''
  if (!file) return
  dbImporting.value = true
  try {
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => resolve(String(reader.result || ''))
      reader.onerror = () => reject(new Error('读取文件失败'))
      reader.readAsDataURL(file)
    })
    const res = await sysApi.importDbFile(dataUrl, 'merge')
    ui.success(res.message || '数据库合并完成')
    await Promise.all([loadDbInfo(), system.refresh()])
  } catch (err) {
    ui.error(`导入失败：${err.message}`)
  } finally {
    dbImporting.value = false
  }
}

async function seedFromWorkspace() {
  dbImporting.value = true
  try {
    const res = await sysApi.seedWorkspaceDb()
    ui.success(res.message || '工作区历史数据已合并')
    await Promise.all([loadDbInfo(), system.refresh()])
  } catch (err) {
    ui.error(`导入失败：${err.message}`)
  } finally {
    dbImporting.value = false
  }
}

// ---------------------------------------------------------------------
// 微信消息
// ---------------------------------------------------------------------
//
// 初始化要扫 1GB+ 进程内存、快照要复制 1GB+ 文件，都不能同步等。
// 所以一律"起后台任务 + 轮询"，进度来自 /api/wechat/status 的 job 字段。
const wechatStatus = ref(null)
const wechatJob = ref(null)
const wechatBusy = ref(false)
let wechatTimer = null

function isSettingOn(v) {
  return ['1', 'true', 'yes', 'on'].includes(String(v ?? '').toLowerCase())
}

const wechatOn = computed(() => isSettingOn(values.value.wechat_enabled))
const wechatSnapshotOn = computed(() => isSettingOn(values.value.wechat_snapshot))
const wechatReady = computed(() => Boolean(wechatStatus.value?.ready))

// 定时批量拉取（多个固定群）
const watchEnabled = ref(false)
const watchInterval = ref(60)
const watchGroups = ref([])
const watchGroupInput = ref('')
const watchOnlyActionable = ref(true)
const watchAutoAssign = ref(true)
const watchMeta = ref(null)
const watchRecentChats = ref([])
const watchSaving = ref(false)
const watchRunning = ref(false)

async function loadWatchConfig() {
  try {
    const cfg = await wechatApi.getWatchConfig()
    watchMeta.value = cfg
    watchEnabled.value = Boolean(cfg.enabled)
    watchInterval.value = Number(cfg.interval_minutes || 60)
    watchGroups.value = Array.isArray(cfg.groups) ? [...cfg.groups] : []
    watchOnlyActionable.value = cfg.only_actionable !== false
    watchAutoAssign.value = cfg.auto_assign !== false
  } catch {
    watchMeta.value = null
  }
}

async function loadWatchRecentChats() {
  try {
    const res = await wechatApi.listChats(12)
    const list = Array.isArray(res?.chats) ? res.chats : []
    watchRecentChats.value = list.filter((c) => c.is_group)
  } catch {
    watchRecentChats.value = []
  }
}

function addWatchGroup(name) {
  const target = String(name ?? watchGroupInput.value).trim()
  if (!target) return
  if (watchGroups.value.includes(target)) {
    ui.info(`「${target}」已在关注列表`)
    return
  }
  if (watchGroups.value.length >= 20) {
    ui.warn('最多添加 20 个关注群')
    return
  }
  watchGroups.value.push(target)
  if (!name) watchGroupInput.value = ''
}

function removeWatchGroup(name) {
  watchGroups.value = watchGroups.value.filter((g) => g !== name)
}

async function saveWatchConfig() {
  const mins = Math.max(15, Math.min(1440, Number(watchInterval.value) || 60))
  watchInterval.value = mins
  watchSaving.value = true
  try {
    const res = await wechatApi.saveWatchConfig({
      enabled: watchEnabled.value,
      interval_minutes: mins,
      groups: watchGroups.value,
      only_actionable: watchOnlyActionable.value,
      auto_assign: watchAutoAssign.value,
    })
    watchMeta.value = res
    watchGroups.value = Array.isArray(res.groups) ? [...res.groups] : []
    ui.success(
      res.enabled
        ? `已开启：每 ${res.interval_minutes} 分钟拉取 ${res.groups.length} 个关注群`
        : '已保存关注群定时设置（当前关闭）'
    )
  } catch (e) {
    ui.error(`保存失败：${e.message}`)
  } finally {
    watchSaving.value = false
  }
}

async function runWatchAllNow() {
  watchRunning.value = true
  try {
    // 先把界面上当前编辑的群列表保存生效再拉取
    await wechatApi.saveWatchConfig({
      enabled: watchEnabled.value,
      interval_minutes: Math.max(15, Math.min(1440, Number(watchInterval.value) || 60)),
      groups: watchGroups.value,
      only_actionable: watchOnlyActionable.value,
      auto_assign: watchAutoAssign.value,
    })
    const res = await wechatApi.runWatchNow()
    await loadWatchConfig()
    ui.success(
      `已拉取 ${res.groups?.length || 0} 个群：新增 ${res.created_count} 条` +
        (res.assigned_count > 0 ? `（${res.assigned_count} 条直达日历）` : '') +
        (res.skipped_duplicates > 0 ? `，跳过重复 ${res.skipped_duplicates} 条` : '')
    )
  } catch (e) {
    ui.error(`批量拉取失败：${e.message}`)
  } finally {
    watchRunning.value = false
  }
}
const wechatRunning = computed(() => Boolean(wechatJob.value?.running))
const wechatProgress = computed(() => {
  const p = wechatJob.value?.progress
  return typeof p === 'number' ? Math.max(0, Math.min(100, p)) : null
})
const wechatLogTail = computed(() => (wechatJob.value?.log || []).slice(-6))

async function refreshWechat() {
  try {
    const st = await wechatApi.getStatus()
    wechatStatus.value = st
    const job = st?.job || st?.last_job
    if (job) wechatJob.value = job
    if (job?.running) startWechatPolling()
  } catch {
    // 微信桥接不可用不该影响设置页其它功能
    wechatStatus.value = null
  }
}

function stopWechatPolling() {
  if (wechatTimer) {
    clearInterval(wechatTimer)
    wechatTimer = null
  }
}

function startWechatPolling() {
  stopWechatPolling()
  wechatTimer = setInterval(async () => {
    try {
      const st = await wechatApi.getStatus()
      wechatStatus.value = st
      wechatJob.value = st.job || st.last_job || wechatJob.value
      if (!st.job?.running) {
        stopWechatPolling()
        wechatBusy.value = false
        if (st.job?.ok) ui.success(st.job.message || '操作完成')
        else if (st.job?.ok === false) ui.error(st.job.error || '操作失败')
        await settings.load()
        await refreshWechat()
      }
    } catch (e) {
      stopWechatPolling()
      wechatBusy.value = false
      ui.error(e.message)
    }
  }, 1500)
}

async function setWechatEnabled(on) {
  const ok = await settings.save({ wechat_enabled: on })
  if (!ok) {
    ui.error(settings.error)
    return
  }
  await refreshWechat()
  if (on && !wechatReady.value) {
    ui.info('已启用。还需要点「初始化」提取密钥（微信要保持登录并运行）')
  }
}

async function runWechatInit() {
  if (wechatRunning.value) return
  wechatBusy.value = true
  try {
    const res = await wechatApi.initWechat()
    wechatJob.value = res.job
    startWechatPolling()
    ui.info('正在提取密钥，请保持微信运行…')
  } catch (e) {
    wechatBusy.value = false
    ui.error(e.message)
  }
}

async function toggleSnapshot(on) {
  if (!on) {
    try {
      await wechatApi.turnOffSnapshot()
      ui.success('已改回查询真库')
      await settings.load()
      await refreshWechat()
    } catch (e) {
      ui.error(e.message)
    }
    return
  }
  wechatBusy.value = true
  try {
    const res = await wechatApi.buildSnapshot()
    wechatJob.value = res.job
    startWechatPolling()
    ui.info('正在复制库文件建立快照…')
  } catch (e) {
    wechatBusy.value = false
    ui.error(e.message)
  }
}

async function dropSnapshot() {
  if (!window.confirm('删除快照会释放一份库文件的磁盘空间，之后查询改回真库。继续？')) return
  try {
    await wechatApi.deleteSnapshot()
    ui.success('快照已删除')
    await settings.load()
    await refreshWechat()
  } catch (e) {
    ui.error(e.message)
  }
}

onMounted(async () => {
  await settings.load()
  loadPreferences()
  loadPrompts()
  loadDbInfo()
  refreshWechat()
  loadWatchConfig().then(() => {
    if (wechatReady.value) loadWatchRecentChats()
  })
})

watch(wechatReady, (ready) => {
  if (ready) loadWatchRecentChats()
})

onUnmounted(stopWechatPolling)
</script>

<template>
  <div class="min-h-0 flex-1 overflow-y-auto px-6 py-5">
    <div class="mx-auto max-w-4xl space-y-4">
      <div>
        <span class="chip bg-accent-soft text-[11px] font-semibold uppercase tracking-wider text-accent-text">
          PREFERENCES
        </span>
        <h1 class="display-title mt-1.5 text-[22px] font-bold text-ink">设置与数据中心</h1>
      </div>

      <!-- ================= 大模型 ================= -->
      <section class="glass-stage rounded-[24px] px-5 py-5">
        <div class="mb-1 flex items-center gap-2">
          <h2 class="text-[14px] font-semibold text-ink">大模型 API</h2>
          <span
            class="chip"
            :class="system.llmConfigured ? 'bg-ok-soft text-ok' : 'bg-surface-3 text-ink-3'"
          >
            {{ system.llmConfigured ? '已配置' : '未配置 · 规则引擎兜底中' }}
          </span>
        </div>
        <p class="mb-3 text-[12px] leading-relaxed text-ink-3">
          兼容 OpenAI 接口格式。不填也能正常使用 —— 分类与截止时间抽取会自动降级到内置规则引擎；点下方可快速填入常用服务商：
        </p>

        <div class="mb-3.5 flex flex-wrap gap-1.5">
          <button
            v-for="p in LLM_PRESETS"
            :key="p.name"
            type="button"
            class="chip cursor-pointer bg-surface-2 text-ink-2 transition hover:bg-accent-soft hover:text-accent-text"
            @click="applyLlmPreset(p)"
          >
            {{ p.name }}
          </button>
        </div>

        <div class="grid gap-3 sm:grid-cols-2">
          <label class="block sm:col-span-2">
            <span class="mb-1 block text-[12px] text-ink-2">Base URL</span>
            <input v-model="values.llm_base_url" class="field" placeholder="https://api.example.com/v1" />
          </label>

          <div class="block">
            <div class="mb-1 flex items-center justify-between gap-2">
              <span class="text-[12px] text-ink-2">模型名</span>
              <button
                type="button"
                class="cursor-pointer rounded-md border border-line bg-surface-2 px-2 py-0.5 text-[11px] text-ink-2 transition hover:border-accent hover:text-accent-text disabled:opacity-50"
                :disabled="fetchingModels"
                @click="fetchModels"
              >
                {{ fetchingModels ? '获取中…' : '获取模型' }}
              </button>
            </div>
            <input
              v-model="values.llm_model"
              class="field"
              list="llm-fetched-models"
              placeholder="deepseek-chat"
            />
            <datalist id="llm-fetched-models">
              <option v-for="m in fetchedModels" :key="m" :value="m" />
            </datalist>
            <select
              v-if="fetchedModels.length"
              class="field mt-1.5"
              :value="fetchedModels.includes(values.llm_model) ? values.llm_model : ''"
              @change="$event.target.value && (values.llm_model = $event.target.value)"
            >
              <option value="">从已获取的 {{ fetchedModels.length }} 个模型中选择…</option>
              <option v-for="m in fetchedModels" :key="m" :value="m">{{ m }}</option>
            </select>
            <span
              v-if="modelsStatus"
              class="mt-1 block text-[11px]"
              :class="modelsStatus.ok ? 'text-ok' : 'text-urgent'"
            >
              {{ modelsStatus.ok ? '✓ ' : '✕ ' }}{{ modelsStatus.message }}
            </span>
          </div>

          <label class="block">
            <span class="mb-1 block text-[12px] text-ink-2">API Key</span>
            <input
              v-model="apiKeyInput"
              type="password"
              class="field"
              autocomplete="off"
              :placeholder="MASKED || '尚未设置'"
            />
            <span class="mt-1 block text-[11px] text-ink-3">
              留空表示不修改。Key 仅保存在本机数据库，不会上传到任何地方。
            </span>
          </label>

          <label class="block">
            <span class="mb-1 block text-[12px] text-ink-2">超时（秒）</span>
            <input v-model.number="values.llm_timeout" type="number" min="5" max="300" class="field" />
          </label>

          <label class="block">
            <span class="mb-1 block text-[12px] text-ink-2">提示词版本</span>
            <select
              class="field"
              :value="prompts.current"
              @change="selectPrompt($event.target.value)"
            >
              <option v-for="p in prompts.versions" :key="p.version" :value="p.version">
                {{ p.version }}
              </option>
              <option v-if="!prompts.versions.length" :value="prompts.current || 'v1'">
                {{ prompts.current || 'v1' }}
              </option>
            </select>
          </label>
        </div>

        <div class="mt-3.5 flex flex-wrap items-center gap-2">
          <button class="btn-primary" :disabled="settings.saving" @click="saveLlm">
            保存
          </button>
          <button class="btn-ghost" :disabled="testing" @click="testConnection">
            {{ testing ? '测试中…' : '测试连接' }}
          </button>

          <span
            v-if="testResult"
            class="text-[12px]"
            :class="testResult.ok ? 'text-ok' : 'text-urgent'"
          >
            {{ testResult.ok ? '✓ ' : '✕ ' }}{{ testResult.message }}
            <span v-if="testResult.elapsed_ms" class="text-ink-3">
              （{{ testResult.elapsed_ms }} ms）
            </span>
            <span v-if="!testResult.ok && testResult.detail" class="ml-1 text-[11px] text-ink-3">
              {{ testResult.detail }}
            </span>
          </span>
        </div>

        <!--
          配好 Key 之后最容易困惑的地方：为什么已有的通知没变化？

          因为已经分析过的通知不会自动重跑（ai_status='done' 就跳过）。
          这个按钮就是那条出路 —— 不加的话用户会以为配置没生效。
        -->
        <div
          v-if="system.llmConfigured"
          class="mt-3 flex flex-wrap items-center gap-2 border-t border-line pt-3"
        >
          <button class="btn-ghost" :disabled="reanalyzing" @click="reanalyzeAll()">
            {{ reanalyzing ? '排队中…' : '用当前配置重新分析全部通知' }}
          </button>
          <span class="text-[11.5px] text-ink-3">
            之前用规则引擎分析过的会重新走一遍大模型
          </span>
        </div>
      </section>

      <!-- ================= 采集 ================= -->
      <section class="glass-stage rounded-[24px] px-5 py-5">
        <h2 class="mb-1 text-[14px] font-semibold text-ink">采集</h2>
        <p class="mb-3.5 text-[12px] leading-relaxed text-ink-3">
          学校站点在安全策略之后，请求频率过高会被临时拦截。
          下面的默认值是实测出来的安全区间，除非有特别理由，不要调低。
        </p>

        <div class="grid gap-3 sm:grid-cols-2">
          <label class="block">
            <span class="mb-1 block text-[12px] text-ink-2">同步间隔（分钟）</span>
            <input v-model.number="values.sync_interval_minutes" type="number" min="10" max="1440" class="field" />
            <span v-if="Number(values.sync_interval_minutes) < 30" class="mt-1 block text-[11px] text-soon">
              ⚠ 短于 30 分钟可能触发站点安全策略
            </span>
          </label>

          <label class="block">
            <span class="mb-1 block text-[12px] text-ink-2">页间间隔（秒）</span>
            <input v-model.number="values.page_interval_seconds" type="number" step="0.5" min="1" max="30" class="field" />
          </label>

          <label class="block">
            <span class="mb-1 block text-[12px] text-ink-2">单次最多翻页</span>
            <input v-model.number="values.max_pages_per_sync" type="number" min="1" max="50" class="field" />
            <span class="mt-1 block text-[11px] text-ink-3">日常增量通常 1 页就够</span>
          </label>

          <label class="block">
            <span class="mb-1 block text-[12px] text-ink-2">首次回填页数</span>
            <input v-model.number="values.initial_backfill_pages" type="number" min="1" max="100" class="field" />
            <span class="mt-1 block text-[11px] text-ink-3">仅首次建库生效，每页 20 条</span>
          </label>
        </div>

        <button class="btn-primary mt-3.5" :disabled="settings.saving" @click="saveCollection">
          保存
        </button>
      </section>

      <!-- ================= 微信消息 ================= -->
      <section class="glass-stage rounded-[24px] px-5 py-5">
        <h2 class="mb-1 text-[14px] font-semibold text-ink">微信消息（可选）</h2>
        <p class="mb-3.5 text-[12px] leading-relaxed text-ink-3">
          让小通能查你本机的微信聊天记录。读取是<b>只读</b>的 —— 不会发消息、不改微信数据；
          密钥只在这台电脑上从微信进程里读出来，不上传任何地方。需要微信处于登录并运行状态。
        </p>

        <div class="flex flex-wrap items-center gap-3">
          <span class="text-[12.5px] text-ink-2">启用微信消息</span>
          <div class="flex gap-0.5 rounded-xl bg-surface-2 p-1">
            <button
              class="rounded-lg px-3 py-1 text-[12.5px] transition"
              :class="wechatOn ? 'bg-accent font-medium text-white shadow-sm' : 'text-ink-2 hover:text-ink'"
              @click="setWechatEnabled(true)"
            >
              开
            </button>
            <button
              class="rounded-lg px-3 py-1 text-[12.5px] transition"
              :class="!wechatOn ? 'bg-accent font-medium text-white shadow-sm' : 'text-ink-2 hover:text-ink'"
              @click="setWechatEnabled(false)"
            >
              关
            </button>
          </div>
          <span
            class="chip text-[11px]"
            :class="wechatReady ? 'bg-ok-soft text-ok' : 'bg-surface-2 text-ink-3'"
          >
            {{ wechatReady ? '已就绪' : '未就绪' }}
          </span>
        </div>

        <p v-if="wechatStatus?.reason" class="mt-2 text-[11.5px] text-soon">
          {{ wechatStatus.reason }}
        </p>

        <div class="mt-3 flex flex-wrap gap-2">
          <button class="btn-ghost" :disabled="wechatBusy || wechatRunning || !wechatOn" @click="runWechatInit">
            {{ wechatStatus?.initialized ? '重新提取密钥' : '初始化（提取密钥）' }}
          </button>
          <button
            class="btn-ghost"
            :disabled="wechatBusy || wechatRunning || !wechatOn"
            @click="toggleSnapshot(!wechatSnapshotOn)"
          >
            {{ wechatSnapshotOn ? '关闭快照' : '建立快照（更稳）' }}
          </button>
          <button
            v-if="wechatStatus?.has_snapshot"
            class="btn-ghost"
            :disabled="wechatBusy || wechatRunning"
            @click="dropSnapshot"
          >
            删除快照
          </button>
        </div>

        <!-- 后台任务进度：扫内存的进度不可知，只显示阶段；复制文件时有百分比 -->
        <div v-if="wechatJob" class="mt-3 rounded-xl bg-surface-2 px-3 py-2.5">
          <div class="flex items-center justify-between gap-3 text-[12px] text-ink-2">
            <span class="min-w-0 truncate">
              <span v-if="wechatRunning">⏳ </span>{{ wechatJob.phase }}
              <span v-if="wechatJob.message" class="text-ink-3"> · {{ wechatJob.message }}</span>
            </span>
            <span v-if="wechatProgress !== null" class="shrink-0 tabular-nums">{{ wechatProgress }}%</span>
          </div>
          <div v-if="wechatProgress !== null" class="mt-1.5 h-1.5 overflow-hidden rounded-full bg-surface">
            <div class="h-full rounded-full bg-accent transition-all" :style="{ width: wechatProgress + '%' }"></div>
          </div>
          <pre
            v-if="wechatLogTail.length"
            class="mt-2 max-h-32 overflow-auto whitespace-pre-wrap text-[11px] leading-relaxed text-ink-3"
          >{{ wechatLogTail.join('\n') }}</pre>
          <p v-if="wechatJob.error" class="mt-1 text-[11.5px] text-soon">{{ wechatJob.error }}</p>
        </div>

        <div v-if="wechatStatus" class="mt-3 grid gap-1.5 text-[11.5px] text-ink-3">
          <div>
            真库：<span class="break-all text-ink-2">{{ wechatStatus.live_db_dir || '未初始化' }}</span>
          </div>
          <div>
            查询：<span class="break-all text-ink-2">{{ wechatStatus.active_db_dir || '—' }}</span>
            <span v-if="wechatStatus.use_snapshot" class="text-ink-3">（快照）</span>
          </div>
          <div>
            微信版本：{{ wechatStatus.detected_version || '未知' }}
            <span class="text-ink-3">（已验证 {{ (wechatStatus.verified_versions || []).join('、') }}）</span>
          </div>
          <div v-if="wechatStatus.state_dir">
            状态/快照目录：<span class="break-all text-ink-2">{{ wechatStatus.state_dir }}</span>
          </div>
          <div v-if="wechatStatus.has_snapshot">
            快照：{{ wechatStatus.snapshot.created_at }} ·
            {{ Math.round((wechatStatus.snapshot.bytes || 0) / 1048576) }}MB
          </div>
        </div>

        <!-- 定时批量拉取（多个固定群） -->
        <div class="mt-4 rounded-2xl border border-line bg-surface-2/70 px-4 py-3.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 class="text-[13px] font-semibold text-ink">定时批量拉取（多个固定群）</h3>
              <p class="mt-0.5 text-[11.5px] text-ink-3">
                软件运行期间（含最小化到系统托盘）按设定间隔自动顺序拉取下方群聊，自动去重且过滤闲聊。
              </p>
            </div>
            <div class="flex gap-0.5 rounded-xl bg-surface p-1">
              <button
                type="button"
                class="rounded-lg px-3 py-1 text-[12px] transition"
                :class="watchEnabled ? 'bg-accent font-medium text-white shadow-sm' : 'text-ink-2 hover:text-ink'"
                @click="watchEnabled = true"
              >
                开启
              </button>
              <button
                type="button"
                class="rounded-lg px-3 py-1 text-[12px] transition"
                :class="!watchEnabled ? 'bg-accent font-medium text-white shadow-sm' : 'text-ink-2 hover:text-ink'"
                @click="watchEnabled = false"
              >
                关闭
              </button>
            </div>
          </div>

          <p v-if="wechatSnapshotOn" class="mt-2 text-[11.5px] text-soon">
            提示：当前开启了「快照模式」，定时拉取读取的是建快照那一刻的副本；如需实时抓新消息请先点上方「关闭快照」。
          </p>

          <div class="mt-3 flex flex-wrap items-center gap-2 text-[12px]">
            <span class="text-ink-2">拉取间隔：</span>
            <button
              v-for="opt in [
                { v: 30, label: '30 分钟' },
                { v: 60, label: '1 小时' },
                { v: 120, label: '2 小时' },
                { v: 240, label: '4 小时' },
              ]"
              :key="opt.v"
              type="button"
              class="chip cursor-pointer transition"
              :class="watchInterval === opt.v ? 'bg-accent text-white' : 'bg-surface text-ink-2 hover:bg-surface-3 hover:text-ink'"
              @click="watchInterval = opt.v"
            >
              {{ opt.label }}
            </button>
            <input
              v-model.number="watchInterval"
              type="number"
              min="15"
              max="1440"
              class="input-base w-20 !py-1 !text-[12px]"
            />
            <span class="text-[11.5px] text-ink-3">分钟（15–1440）</span>
          </div>

          <div class="mt-3">
            <div class="mb-1.5 text-[12px] text-ink-2">
              已关注群聊（{{ watchGroups.length }} 个）：
            </div>
            <div v-if="watchGroups.length" class="mb-2 flex flex-wrap gap-1.5">
              <span
                v-for="g in watchGroups"
                :key="g"
                class="chip flex items-center gap-1 bg-accent-soft text-accent-text"
              >
                <span>[群] {{ g }}</span>
                <button
                  type="button"
                  class="ml-0.5 cursor-pointer rounded px-0.5 text-[11px] hover:bg-accent/20"
                  :aria-label="`移除 ${g}`"
                  @click="removeWatchGroup(g)"
                >
                  ×
                </button>
              </span>
            </div>
            <p v-else class="mb-2 text-[11.5px] text-ink-3">
              还没有添加关注群，可从下方最近群点选或手动输入群名添加。
            </p>

            <div class="flex flex-wrap gap-2">
              <input
                v-model="watchGroupInput"
                type="text"
                placeholder="输入群聊名称后回车添加"
                class="input-base min-w-[200px] flex-1 !py-1.5 !text-[12px]"
                @keyup.enter="addWatchGroup()"
              />
              <button type="button" class="btn-ghost !py-1.5 !text-[12px]" @click="addWatchGroup()">
                添加群
              </button>
            </div>

            <div v-if="watchRecentChats.length" class="mt-2 flex flex-wrap items-center gap-1.5">
              <span class="text-[11px] text-ink-3">快速添加：</span>
              <button
                v-for="c in watchRecentChats.slice(0, 8)"
                :key="c.username || c.chat"
                type="button"
                class="chip cursor-pointer bg-surface text-[11px] text-ink-2 transition hover:bg-surface-3 hover:text-ink"
                @click="addWatchGroup(c.chat)"
              >
                + {{ c.chat }}
              </button>
            </div>
          </div>

          <div class="mt-3 flex flex-wrap items-center gap-4 text-[12px] text-ink-2">
            <label class="flex cursor-pointer items-center gap-1.5">
              <input v-model="watchOnlyActionable" type="checkbox" class="rounded border-line-2 accent-accent" />
              <span>仅提通知/截止事</span>
            </label>
            <label class="flex cursor-pointer items-center gap-1.5">
              <input v-model="watchAutoAssign" type="checkbox" class="rounded border-line-2 accent-accent" />
              <span>有截止日直达日历</span>
            </label>
          </div>

          <div class="mt-3 flex flex-wrap items-center gap-2">
            <button
              type="button"
              class="btn-primary !py-1.5 !text-[12px]"
              :disabled="watchSaving"
              @click="saveWatchConfig"
            >
              {{ watchSaving ? '保存中…' : '保存定时设置' }}
            </button>
            <button
              type="button"
              class="btn-ghost !py-1.5 !text-[12px]"
              :disabled="watchRunning || !wechatReady || !watchGroups.length"
              @click="runWatchAllNow"
            >
              {{ watchRunning ? '批量拉取中…' : `立即拉取全部关注群 (${watchGroups.length})` }}
            </button>
          </div>

          <div v-if="watchMeta" class="mt-2.5 flex flex-wrap gap-x-4 gap-y-1 text-[11.5px] text-ink-3">
            <span>下次自动执行：{{ watchMeta.next_run_at ? watchMeta.next_run_at.replace('T', ' ') : '未开启' }}</span>
            <span v-if="watchMeta.last_run_at">上次执行：{{ watchMeta.last_run_at.replace('T', ' ') }}</span>
            <span v-if="watchMeta.last_skip_reason" class="text-soon">跳过：{{ watchMeta.last_skip_reason }}</span>
            <span v-if="watchMeta.last_result">
              上次汇总：扫描 {{ watchMeta.last_result.fetched_count }} 条 · 新增 {{ watchMeta.last_result.created_count }} 条（直达日历 {{ watchMeta.last_result.assigned_count }} 条）
            </span>
          </div>
        </div>
      </section>

      <!-- ================= 界面与星空视觉 ================= -->
      <section class="glass-stage rounded-[24px] px-5 py-5">
        <h2 class="mb-3 text-[14px] font-semibold text-ink">界面与星空视觉</h2>
        <div class="flex flex-wrap items-center gap-3">
          <span class="text-[12.5px] text-ink-2">明暗主题</span>
          <div class="flex gap-0.5 rounded-xl bg-surface-2 p-1">
            <button
              v-for="t in [
                { key: 'auto', label: '跟随系统' },
                { key: 'light', label: '浅色' },
                { key: 'dark', label: '深色' },
              ]"
              :key="t.key"
              class="rounded-lg px-3 py-1 text-[12.5px] transition"
              :class="
                settings.theme === t.key
                  ? 'bg-accent font-medium text-white shadow-sm'
                  : 'text-ink-2 hover:text-ink'
              "
              @click="settings.setTheme(t.key)"
            >
              {{ t.label }}
            </button>
          </div>
        </div>

        <div class="mt-4">
          <span class="mb-2 block text-[12.5px] text-ink-2">星空与粒子氛围预设</span>
          <div class="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
            <button
              v-for="p in VISUAL_PRESETS"
              :key="p.key"
              class="rounded-2xl border px-3 py-2.5 text-left transition"
              :class="
                settings.visualPreset === p.key
                  ? 'border-accent bg-accent-soft text-accent-text'
                  : 'border-line bg-surface-2 text-ink-2 hover:border-line-2'
              "
              @click="settings.setVisualPreset(p.key)"
            >
              <div class="text-[12.5px] font-semibold">{{ p.label }}</div>
              <div class="mt-0.5 text-[11px] opacity-80">{{ p.desc }}</div>
            </button>
          </div>
        </div>
      </section>

      <!-- ================= 分类偏好 ================= -->
      <section class="glass-stage rounded-[24px] px-5 py-5">
        <h2 class="mb-1 text-[14px] font-semibold text-ink">
          分类偏好（{{ preferences.length }} 条）
        </h2>
        <p class="mb-3.5 text-[12px] leading-relaxed text-ink-3">
          你在详情里修正分类时，程序会学到规则：改一条只记标题关键词；
          同一单位改满 2 条才记单位规则 —— 避免"我只改了一条，怎么整个部门都变了"。
        </p>

        <div v-if="!preferences.length" class="text-[12px] text-ink-3">
          还没有学到任何偏好
        </div>

        <div
          v-for="r in preferences"
          :key="r.id"
          class="flex items-center gap-2.5 border-b border-line py-1.5 text-[12px] last:border-0"
        >
          <span class="chip bg-surface-3 text-ink-3">
            {{ r.match_type === 'department' ? '单位' : '关键词' }}
          </span>
          <span class="min-w-0 flex-1 truncate text-ink-2" :title="r.match_value">
            {{ r.match_value }}
          </span>
          <span class="text-ink-3">→</span>
          <span class="chip bg-accent-soft text-accent-text">{{ r.target_category }}</span>
          <span v-if="r.hit_count" class="tnum text-[11px] text-ink-3">
            命中 {{ r.hit_count }}
          </span>
          <button class="btn-quiet !px-1.5 !py-0.5" @click="removePreference(r.id)">✕</button>
        </div>
      </section>

      <!-- ================= 数据 ================= -->
      <section class="glass-stage rounded-[24px] px-5 py-5">
        <h2 class="mb-3 text-[14px] font-semibold text-ink">数据</h2>

        <div v-if="dbInfo" class="mb-3 grid gap-2 sm:grid-cols-4">
          <div v-for="s in [
            { label: '通知总数', value: dbInfo.stats.total },
            { label: '已分析', value: dbInfo.stats.ai_done },
            { label: '未读', value: dbInfo.stats.unread },
            { label: '待分析', value: dbInfo.stats.ai_pending },
          ]" :key="s.label">
            <div class="tnum text-[18px] font-bold text-ink">{{ s.value }}</div>
            <div class="text-[11px] text-ink-3">{{ s.label }}</div>
          </div>
        </div>

        <p v-if="dbInfo" class="mb-3 break-all text-[11px] text-ink-3">
          数据库：{{ dbInfo.path }}（{{ (dbInfo.size_bytes / 1024).toFixed(1) }} KB）
        </p>

        <div class="flex flex-wrap gap-2">
          <button class="btn-primary" @click="downloadDbBackup">导出 .db 完整备份</button>
          <button class="btn-ghost" :disabled="dbImporting" @click="dbFileInput?.click()">
            {{ dbImporting ? '导入中…' : '导入 / 合并 .db' }}
          </button>
          <button
            v-if="dbInfo?.workspace_seed_available"
            class="btn-ghost"
            :disabled="dbImporting"
            @click="seedFromWorkspace"
          >
            合并工作区历史库
          </button>
          <button class="btn-ghost" @click="exportData">导出为 JSON</button>
          <button class="btn-ghost" @click="resetAll">恢复默认设置</button>
          <input
            ref="dbFileInput"
            type="file"
            accept=".db,.sqlite,.sqlite3"
            class="hidden"
            @change="handleDbFileSelect"
          />
        </div>
        <p class="mt-2 text-[11px] text-ink-3">
          「导入 / 合并 .db」会自动按指纹去重并入历史通知、截取任务与个人日程，不会清空现有数据；恢复默认设置保留 API Key。
        </p>
      </section>

      <!-- ================= 关于与更新 ================= -->
      <section class="glass-stage rounded-[24px] px-5 py-5">
        <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 class="text-[14px] font-semibold text-ink">关于与版本更新</h2>
          <span class="tnum rounded-full bg-surface-2 px-2.5 py-0.5 text-[11px] text-ink-2">
            当前版本 v{{ system.health?.version || system.updateInfo?.current_version || '0.3.0' }}
          </span>
        </div>

        <div class="mb-3 rounded-xl border border-line bg-surface-2/50 px-3.5 py-3">
          <div class="grid gap-2.5 sm:grid-cols-[1fr_auto] sm:items-end">
            <label class="block">
              <span class="mb-1 block text-[11.5px] text-ink-2">
                GitHub 仓库（填写 <code class="text-ink">用户名/仓库名</code> 或完整链接，留空则不检查）
              </span>
              <input
                v-model="values.update_repo"
                type="text"
                placeholder="例如：yourname/campus-message-search"
                class="w-full rounded-xl border border-line bg-surface px-3 py-1.5 text-[12.5px] text-ink outline-none focus:border-accent"
              />
            </label>
            <button
              class="btn-ghost whitespace-nowrap"
              :disabled="checkingUpdate"
              @click="saveAndCheckUpdate"
            >
              {{ checkingUpdate ? '检查中…' : '保存并检查更新' }}
            </button>
          </div>

          <div class="mt-2.5 flex flex-wrap items-center justify-between gap-2 text-[11.5px]">
            <label class="flex cursor-pointer items-center gap-1.5 text-ink-2">
              <input
                type="checkbox"
                :checked="values.update_check_enabled !== '0' && values.update_check_enabled !== false"
                @change="settings.save({ update_check_enabled: $event.target.checked })"
              />
              <span>启动软件时异步检查 GitHub Release 新版本（超时静默跳过）</span>
            </label>
            <div v-if="updateResult || system.updateInfo" class="flex items-center gap-2">
              <span
                :class="(updateResult || system.updateInfo).has_update ? 'font-medium text-accent-text' : 'text-ink-3'"
              >
                {{ (updateResult || system.updateInfo).message }}
              </span>
              <a
                v-if="(updateResult || system.updateInfo).has_update && (updateResult || system.updateInfo).release_url"
                :href="(updateResult || system.updateInfo).asset_url || (updateResult || system.updateInfo).release_url"
                target="_blank"
                rel="noopener noreferrer"
                class="font-medium text-accent-text underline"
              >
                前往下载
              </a>
            </div>
          </div>
        </div>

        <div class="space-y-1 text-[12px] leading-relaxed text-ink-2">
          <p>校园消息检索 · 一站式收件箱</p>
          <p class="text-ink-3">
            数据来源：深圳技术大学公文通（西安博达 CMS）。
            本程序不绕过任何安全机制 —— 登录由你在学校官方页面完成，
            程序只复用你自己浏览器的会话；请求频率也刻意压得很低。
          </p>
          <p class="text-ink-3">
            凭证仅在学校官方页面输入，本程序不接触、不存储、不转发。
          </p>
        </div>
      </section>
    </div>
  </div>
</template>
