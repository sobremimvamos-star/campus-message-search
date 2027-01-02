<script setup>
/**
 * 网页级信息收集工作室 —— 声呐雷达视觉卡 + 标尺瞄准拖放区 + Spotlight 待分配流 + 悬浮拼接坞。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import * as wechatApi from '@/api/wechat'
import SpotlightCard from '@/components/SpotlightCard.vue'
import { localDateStr } from '@/stores/calendar'
import { useCapturesStore } from '@/stores/captures'
import { useSystemStore } from '@/stores/system'
import { useUiStore } from '@/stores/ui'
import { categoryStyle } from '@/utils/category'

const CATEGORIES = ['教务', '科研', '竞赛', '讲座', '奖学金', '就业', '活动', '行政', '其他']

const router = useRouter()
const captures = useCapturesStore()
const system = useSystemStore()
const ui = useUiStore()

const pasteText = ref('')
const submitting = ref(false)
const dragging = ref(false)
const reocringId = ref(null)
const refiningId = ref(null)
const fileInput = ref(null)
const previewImage = ref('')

const wechatChecked = ref(false)
const wechatReady = ref(false)
const wechatChats = ref([])
const wechatChatInput = ref('')
const wechatOnlyActionable = ref(true)
const wechatAutoAssign = ref(true)
const wechatUseLlm = ref(
  typeof window !== 'undefined' ? window.localStorage.getItem('wechat_use_llm') !== '0' : true
)
watch(wechatUseLlm, (v) => {
  try {
    window.localStorage.setItem('wechat_use_llm', v ? '1' : '0')
  } catch {
    /* ignore */
  }
})
const wechatSyncing = ref(false)
const wechatLastResult = ref(null)
const wechatDetailTab = ref('created')
const wechatWatchGroups = ref([])
const wechatWatchSyncing = ref(false)
const wechatSuggestOpen = ref(false)
const wechatRemoteMatches = ref([])
const wechatSearching = ref(false)
let wechatSearchTimer = null
let wechatSearchSeq = 0

const wechatSuggestions = computed(() => {
  const q = wechatChatInput.value.trim().toLowerCase()
  const base = q ? wechatRemoteMatches.value : wechatChats.value
  const out = []
  const seen = new Set()
  const push = (item) => {
    const key = item.username || item.chat
    if (!item.chat || seen.has(key)) return
    seen.add(key)
    out.push(item)
  }
  if (q) {
    // 先瞬时筛一遍已加载会话，避免等接口时闪烁空白
    for (const c of wechatChats.value) {
      if ((c.chat || '').toLowerCase().includes(q)) push(c)
    }
  }
  for (const c of base) {
    if (!q || (c.chat || '').toLowerCase().includes(q) || (c.username || '').toLowerCase().includes(q)) {
      push(c)
    }
  }
  return out.sort((a, b) => Number(Boolean(b.is_group)) - Number(Boolean(a.is_group))).slice(0, 20)
})

function triggerWechatChatSearch() {
  const q = wechatChatInput.value.trim()
  if (wechatSearchTimer) clearTimeout(wechatSearchTimer)
  if (!wechatReady.value || !q || wechatSyncing.value) {
    wechatRemoteMatches.value = []
    wechatSearching.value = false
    return
  }
  const seq = ++wechatSearchSeq
  wechatSearching.value = true
  wechatSearchTimer = setTimeout(async () => {
    try {
      const res = await wechatApi.findChats(q, 20)
      if (seq === wechatSearchSeq) {
        wechatRemoteMatches.value = Array.isArray(res?.chats) ? res.chats : []
      }
    } catch {
      if (seq === wechatSearchSeq) wechatRemoteMatches.value = []
    } finally {
      if (seq === wechatSearchSeq) wechatSearching.value = false
    }
  }, 180)
}

function onWechatInputFocus() {
  wechatSuggestOpen.value = true
  if (wechatChatInput.value.trim()) triggerWechatChatSearch()
}

function onWechatInputBlur() {
  setTimeout(() => {
    wechatSuggestOpen.value = false
  }, 140)
}

function pickWechatChat(chatName) {
  wechatChatInput.value = chatName
  wechatSuggestOpen.value = false
}

watch(wechatChatInput, () => {
  if (wechatSuggestOpen.value) triggerWechatChatSearch()
})

function defaultPullTab(res) {
  if (!res) return 'created'
  if ((res.created_count || 0) > 0) return 'created'
  if ((res.skipped_duplicates || 0) > 0) return 'skipped'
  if ((res.filtered_count || 0) > 0) return 'filtered'
  return 'all'
}

function selectPullTab(tab) {
  if (wechatDetailTab.value === tab && (wechatLastResult.value?.created_count || 0) > 0) {
    wechatDetailTab.value = 'created'
    return
  }
  wechatDetailTab.value = tab
}

const pullTraceRows = computed(() => {
  const res = wechatLastResult.value
  if (!res) return []
  const toCreatedRow = (it) => ({
    key: `c-${it.id}`,
    kind: it.status === 'assigned' ? 'assigned' : 'pending',
    badge:
      it.status === 'assigned'
        ? `已入日历${it.deadline ? ' ' + it.deadline : ''}${it.due_time ? ' ' + it.due_time : ''}`
        : '待分配',
    tag: it.suggested_category || '',
    text: it.title || '',
    meta: '',
  })
  const toTraceRow = (it, kind, i) => ({
    key: `${kind}-${i}`,
    kind,
    badge: it.reason || (kind === 'skipped' ? '已在工作台' : '已过滤'),
    tag: it.chat && (res.groups?.length || 0) > 1 ? it.chat : '',
    text: it.content || '(空消息)',
    meta: it.time || '',
  })

  const created = (res.items || []).map(toCreatedRow)
  const filtered = (res.filtered_items || []).map((x, i) => toTraceRow(x, 'filtered', i))
  const skipped = (res.skipped_items || []).map((x, i) => toTraceRow(x, 'skipped', i))

  if (wechatDetailTab.value === 'assigned') return created.filter((r) => r.kind === 'assigned')
  if (wechatDetailTab.value === 'pending') return created.filter((r) => r.kind === 'pending')
  if (wechatDetailTab.value === 'filtered') return filtered
  if (wechatDetailTab.value === 'skipped') return skipped
  if (wechatDetailTab.value === 'all') return [...created, ...skipped, ...filtered]
  return created
})

const drafts = reactive({})
const expandedIds = reactive({})
const selectedIds = ref([])

const mergeOpen = ref(false)
const mergeOrderedIds = ref([])
const mergeForm = reactive({
  title: '',
  content: '',
  deadline: '',
  due_time: '',
  category: '其他',
})

function todayOffset(days = 0) {
  const d = new Date()
  d.setDate(d.getDate() + days)
  return localDateStr(d)
}

function ensureDraft(item) {
  if (!drafts[item.id]) {
    drafts[item.id] = {
      title: item.title || '',
      content: item.content || '',
      task_date: item.deadline || todayOffset(0),
      due_time: item.due_time || '',
      category: item.suggested_category || '其他',
      priority: 'normal',
      also_add_to_inbox: false,
      editing: false,
    }
  }
  return drafts[item.id]
}

watch(
  () => captures.items,
  (list) => {
    const valid = new Set(list.map((i) => i.id))
    selectedIds.value = selectedIds.value.filter((id) => valid.has(id))
    for (const item of list) {
      if (!drafts[item.id] || !drafts[item.id].editing) {
        drafts[item.id] = {
          title: item.title || '',
          content: item.content || '',
          task_date: item.deadline || todayOffset(0),
          due_time: item.due_time || '',
          category: item.suggested_category || '其他',
          priority: 'normal',
          also_add_to_inbox: false,
          editing: false,
        }
      }
    }
  },
  { immediate: true, deep: true }
)

const isPendingTab = computed(() => captures.statusFilter === 'pending')

function toggleSelect(id) {
  const idx = selectedIds.value.indexOf(id)
  if (idx >= 0) selectedIds.value.splice(idx, 1)
  else selectedIds.value.push(id)
}

const allSelected = computed(
  () =>
    isPendingTab.value &&
    captures.items.length > 0 &&
    captures.items.every((it) => selectedIds.value.includes(it.id))
)

function toggleSelectAll() {
  if (allSelected.value) selectedIds.value = []
  else selectedIds.value = captures.items.map((it) => it.id)
}

async function retractLatest() {
  if (!captures.items.length) return
  await doRetract(captures.items[0])
}

async function toggleCaptureMode() {
  try {
    const snap = await captures.setEnabled(!captures.enabled)
    ui.info(snap.message || (snap.enabled ? '已开启信息截取' : '已关闭信息截取'))
  } catch (e) {
    ui.error(`切换失败：${e.message}`)
  }
}

async function submitPasteText() {
  const txt = pasteText.value.trim()
  if (!txt) {
    ui.warn('先贴入一段微信消息或通知吧')
    return
  }
  submitting.value = true
  try {
    const res = await captures.captureText(txt)
    pasteText.value = ''
    ui.success(`已拆解 ${res.created_count} 条待分配任务`)
  } catch (e) {
    ui.error(`拆解失败：${e.message}`)
  } finally {
    submitting.value = false
  }
}

function readBlobAsBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ''))
    reader.onerror = reject
    reader.readAsDataURL(blob)
  })
}

async function ingestImageFile(file) {
  if (!file) return
  submitting.value = true
  try {
    const b64 = await readBlobAsBase64(file)
    const res = await captures.captureImage(b64)
    ui.success(`识图完成，已拆出 ${res.created_count} 条任务`)
  } catch (err) {
    ui.error(`截图识别失败：${err.message}`)
  } finally {
    submitting.value = false
  }
}

async function handleAreaPaste(e) {
  const items = e.clipboardData?.items || []
  for (const it of items) {
    if (it.type.startsWith('image/')) {
      e.preventDefault()
      await ingestImageFile(it.getAsFile())
      return
    }
  }
}

async function handleDrop(e) {
  dragging.value = false
  const file = e.dataTransfer?.files?.[0]
  if (file && file.type.startsWith('image/')) {
    await ingestImageFile(file)
  }
}

async function handleFileSelect(e) {
  const file = e.target.files?.[0]
  if (file) await ingestImageFile(file)
  if (fileInput.value) fileInput.value.value = ''
}

async function doReocr(item) {
  reocringId.value = item.id
  try {
    const updated = await captures.reocr(item.id)
    drafts[item.id] = {
      title: updated.title || '',
      content: updated.content || '',
      task_date: updated.deadline || todayOffset(0),
      due_time: updated.due_time || '',
      category: updated.suggested_category || '其他',
      priority: 'normal',
      also_add_to_inbox: false,
      editing: false,
    }
    ui.success(`重新识别完成：${updated.title}`)
  } catch (e) {
    ui.error(`重新识别失败：${e.message}`)
  } finally {
    reocringId.value = null
  }
}

async function doRefine(item) {
  refiningId.value = item.id
  try {
    const updated = await captures.refine(item.id)
    drafts[item.id] = {
      title: updated.title || '',
      content: updated.content || '',
      task_date: updated.deadline || todayOffset(0),
      due_time: updated.due_time || '',
      category: updated.suggested_category || '其他',
      priority: 'normal',
      also_add_to_inbox: false,
      editing: false,
    }
    ui.success(`提炼完成：${updated.title}`)
  } catch (e) {
    ui.error(`提炼失败：${e.message}`)
  } finally {
    refiningId.value = null
  }
}

async function saveEdit(item) {
  const d = ensureDraft(item)
  try {
    await captures.updateItem(item.id, {
      title: d.title,
      content: d.content,
      deadline: d.task_date || '',
      due_time: d.due_time || '',
      suggested_category: d.category,
    })
    d.editing = false
    ui.success('已保存')
  } catch (e) {
    ui.error(`保存失败：${e.message}`)
  }
}

async function doRetract(item) {
  try {
    await captures.retract(item.id)
    ui.info(`已撤回「${item.title}」`)
  } catch (e) {
    ui.error(`撤回失败：${e.message}`)
  }
}

async function retractSelected() {
  const ids = [...selectedIds.value]
  if (!ids.length) return
  for (const id of ids) {
    await captures.retract(id)
  }
  selectedIds.value = []
  ui.info(`已批量撤回 ${ids.length} 条任务`)
}

async function doRestore(item) {
  try {
    await captures.restore(item.id)
    ui.success(`已恢复「${item.title}」`)
  } catch (e) {
    ui.error(`恢复失败：${e.message}`)
  }
}

async function doAssign(item) {
  const d = ensureDraft(item)
  if (!d.task_date) {
    ui.warn('请先选择目标日期')
    return
  }
  try {
    await captures.assign(item.id, {
      task_date: d.task_date,
      title: d.title,
      description: d.content,
      due_time: d.due_time,
      category: d.category,
      priority: d.priority,
      also_add_to_inbox: d.also_add_to_inbox,
    })
    ui.success(`已送入 ${d.task_date} 的日历`)
  } catch (e) {
    ui.error(`分配失败：${e.message}`)
  }
}

const mergeItems = computed(() =>
  mergeOrderedIds.value
    .map((id) => captures.items.find((x) => x.id === id))
    .filter(Boolean)
)

const mergeImages = computed(() => {
  const imgs = []
  for (const it of mergeItems.value) {
    for (const img of it.image_paths || []) {
      if (!imgs.includes(img)) imgs.push(img)
    }
  }
  return imgs
})

function syncMergedContentFromOrder() {
  mergeForm.content = mergeItems.value.map((it) => it.content || it.title).join('\n\n---\n\n')
}

function openMergeModal() {
  if (selectedIds.value.length < 2) {
    ui.warn('请至少勾选 2 张卡片进行拼接')
    return
  }
  mergeOrderedIds.value = [...selectedIds.value]
  const chosen = mergeItems.value
  mergeForm.title = chosen.map((it) => it.title).slice(0, 2).join(' + ')
  syncMergedContentFromOrder()
  mergeForm.deadline = chosen.find((it) => it.deadline)?.deadline || ''
  mergeForm.due_time = chosen.find((it) => it.due_time)?.due_time || ''
  mergeForm.category =
    chosen.find((it) => it.suggested_category && it.suggested_category !== '其他')?.suggested_category ||
    '其他'
  mergeOpen.value = true
}

function moveMergeItem(idx, delta) {
  const target = idx + delta
  if (target < 0 || target >= mergeOrderedIds.value.length) return
  const arr = [...mergeOrderedIds.value]
  ;[arr[idx], arr[target]] = [arr[target], arr[idx]]
  mergeOrderedIds.value = arr
  syncMergedContentFromOrder()
}

async function confirmMerge() {
  if (!mergeForm.title.trim()) {
    ui.warn('请填写合并后的标题')
    return
  }
  try {
    const item = await captures.merge({
      task_ids: mergeOrderedIds.value,
      title: mergeForm.title.trim(),
      content: mergeForm.content,
      deadline: mergeForm.deadline || null,
      due_time: mergeForm.due_time || '',
      category: mergeForm.category,
    })
    mergeOpen.value = false
    selectedIds.value = []
    ui.success(`已拼接为「${item.title}」`)
  } catch (e) {
    ui.error(`合并失败：${e.message}`)
  }
}

async function loadWechatBridge() {
  try {
    const st = await wechatApi.getStatus()
    wechatReady.value = Boolean(st?.ready)
    if (wechatReady.value) {
      const res = await wechatApi.listChats(12)
      const chats = res?.chats || []
      wechatChats.value = [...chats].sort((a, b) => Number(b.is_group) - Number(a.is_group))
      if (!wechatChatInput.value && wechatChats.value.length) {
        const firstGroup = wechatChats.value.find((c) => c.is_group) || wechatChats.value[0]
        wechatChatInput.value = firstGroup.chat || ''
      }
      try {
        const wc = await wechatApi.getWatchConfig()
        wechatWatchGroups.value = Array.isArray(wc?.groups) ? wc.groups : []
      } catch {
        wechatWatchGroups.value = []
      }
    }
  } catch {
    wechatReady.value = false
  } finally {
    wechatChecked.value = true
  }
}

async function syncWechatGroup() {
  if (wechatSyncing.value || wechatWatchSyncing.value) return
  const target = wechatChatInput.value.trim()
  if (!target) {
    ui.warn('请先选择或输入一个微信群名 / 联系人')
    return
  }
  wechatSyncing.value = true
  try {
    const res = await captures.ingestWechatChat({
      chat: target,
      limit: 20,
      only_actionable: wechatOnlyActionable.value,
      auto_assign: wechatAutoAssign.value,
      use_llm: wechatUseLlm.value,
    })
    wechatLastResult.value = {
      ...res,
      ranAt: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
    }
    wechatDetailTab.value = defaultPullTab(res)
    if (res.created_count === 0) {
      ui.info(
        res.skipped_duplicates
          ? `「${res.chat}」近 ${res.fetched_count} 条消息无新增（${res.skipped_duplicates} 条已在工作台）`
          : `「${res.chat}」近 ${res.fetched_count} 条消息未发现待办通知`
      )
    } else {
      const parts = [`从「${res.chat}」提取 ${res.created_count} 条待办（${res.mode === 'llm' ? 'AI 智能整理' : '离线规则整理'}）`]
      if (res.assigned_count > 0) parts.push(`${res.assigned_count} 条有截止日已直达日历`)
      if (res.skipped_duplicates > 0) parts.push(`跳过 ${res.skipped_duplicates} 条重复`)
      ui.success(parts.join('，'))
    }
  } catch (e) {
    ui.error(`微信同步失败：${e.message}`)
  } finally {
    wechatSyncing.value = false
  }
}

async function syncAllWatchedGroups() {
  wechatWatchSyncing.value = true
  try {
    const res = await wechatApi.runWatchNow()
    wechatLastResult.value = {
      ...res,
      ranAt: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
    }
    wechatDetailTab.value = defaultPullTab(res)
    await captures.load(captures.statusFilter || 'pending')
    if (res.created_count === 0) {
      ui.info(`已拉取 ${res.groups?.length || 0} 个关注群，无新增待办（跳过重复 ${res.skipped_duplicates || 0} 条）`)
    } else {
      ui.success(
        `已拉取 ${res.groups?.length || 0} 个关注群：新增 ${res.created_count} 条` +
          (res.assigned_count > 0 ? `（${res.assigned_count} 条已直达日历）` : '')
      )
    }
  } catch (e) {
    ui.error(`批量拉取关注群失败：${e.message}`)
  } finally {
    wechatWatchSyncing.value = false
  }
}

onMounted(() => {
  captures.load('pending')
  captures.startWatchingPoll()
  loadWechatBridge()
})

onBeforeUnmount(() => {
  if (wechatSearchTimer) clearTimeout(wechatSearchTimer)
  captures.stopWatchingPoll()
})
</script>

<template>
  <div class="relative min-h-0 min-w-0 flex-1 overflow-y-auto px-6 pb-24 pt-3">
    <div class="mx-auto flex w-full max-w-6xl flex-col gap-5">
      <!-- 网页级 Bento Hero 双翼工作室 -->
      <section class="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <!-- 左翼 (5列)：全息声呐雷达可视化卡 -->
        <SpotlightCard
          prism
          class="cursor-pointer rounded-[24px] p-5 lg:col-span-5"
          :class="captures.enabled && 'ring-2 ring-cat-green-soft'"
          @click="toggleCaptureMode"
        >
          <div class="flex h-full items-center gap-5">
            <!-- 动态同心圆 + 扫描扇形激光声呐视觉 -->
            <div class="relative flex h-24 w-24 flex-none items-center justify-center">
              <span
                class="pointer-events-none absolute inset-0 rounded-full border transition-all duration-700"
                :class="
                  captures.enabled
                    ? 'animate-ping border-[#10b981] opacity-35'
                    : 'border-line-2 opacity-60'
                "
              />
              <span
                class="pointer-events-none absolute inset-2 rounded-full border border-dashed transition-colors"
                :class="captures.enabled ? 'radar-sweep border-[#22d3ee]/60' : 'border-line'"
              />
              <span
                v-if="captures.enabled"
                class="radar-sweep pointer-events-none absolute inset-2.5 rounded-full opacity-55"
                style="background: conic-gradient(from 0deg, rgba(16, 185, 129, 0.45), rgba(34, 211, 238, 0.12) 65deg, transparent 110deg);"
              />
              <span
                class="relative flex h-12 w-12 items-center justify-center rounded-2xl text-white shadow-[0_0_20px_rgba(79,70,229,0.35)] transition-all"
                :class="
                  captures.enabled
                    ? 'bg-gradient-to-br from-[#10b981] to-[#06b6d4] shadow-[0_0_24px_rgba(16,185,129,0.5)]'
                    : 'bg-gradient-to-br from-accent via-[#3b82f6] to-[#06b6d4]'
                "
              >
                <svg class="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                  <path d="M12 2a10 10 0 1 0 10 10" />
                  <path d="M12 6a6 6 0 1 0 6 6" />
                  <circle cx="12" cy="12" r="2" />
                </svg>
              </span>
            </div>

            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-2">
                <span class="chip !bg-surface-3 !text-[10.5px] !text-ink-2">
                  {{ captures.enabled ? 'RADAR ACTIVE' : 'STANDBY' }}
                </span>
                <span class="tnum text-[11.5px] text-ink-3">待分配 {{ captures.pendingCount }}</span>
              </div>
              <h1 class="display-title mt-1.5 text-[19px] font-bold text-ink">
                {{ captures.enabled ? '正在实时捕获剪贴板' : '开启微信 / 全屏信息截取' }}
              </h1>
              <p class="mt-1 text-[12px] leading-relaxed text-ink-2">
                {{
                  captures.enabled
                    ? '去微信 Ctrl+C 或截图（写入剪贴板）将自动飞入下方；误截按 Ctrl+Alt+X 撤回。'
                    : '点击雷达或按 Ctrl+Alt+C 启动全局监听，用完再关不打扰日常复制。'
                }}
              </p>
            </div>
          </div>
        </SpotlightCard>

        <!-- 右翼 (7列)：带四个精准对焦角标的 Magic Dropzone -->
        <SpotlightCard :interactive="false" class="rounded-[24px] p-4 lg:col-span-7">
          <div
            class="relative flex h-full flex-col justify-between gap-3 rounded-2xl border border-dashed p-3.5 transition-all"
            :class="
              dragging
                ? 'border-accent bg-accent-soft'
                : 'border-line-2 bg-surface-2'
            "
            @dragover.prevent="dragging = true"
            @dragleave.prevent="dragging = false"
            @drop.prevent="handleDrop"
          >
            <!-- Figma / Vercel 风格四角标线 -->
            <span class="pointer-events-none absolute -left-px -top-px h-2.5 w-2.5 rounded-tl border-l-2 border-t-2 border-accent" />
            <span class="pointer-events-none absolute -right-px -top-px h-2.5 w-2.5 rounded-tr border-r-2 border-t-2 border-accent" />
            <span class="pointer-events-none absolute -bottom-px -left-px h-2.5 w-2.5 rounded-bl border-b-2 border-l-2 border-accent" />
            <span class="pointer-events-none absolute -bottom-px -right-px h-2.5 w-2.5 rounded-br border-b-2 border-r-2 border-accent" />

            <textarea
              v-model="pasteText"
              rows="2"
              class="min-w-0 flex-1 resize-none bg-transparent px-1 text-[13px] text-ink outline-none placeholder:text-ink-3"
              placeholder="把群消息文字直接贴入此处，或 Ctrl+V / 拖拽微信截图到这里（内置离线 RapidOCR 识图 + 自动拆解）…"
              @paste="handleAreaPaste"
            />

            <div class="flex flex-wrap items-center justify-between gap-2 pt-1">
              <div class="flex items-center gap-2 text-[11.5px] text-ink-3">
                <span class="chip !bg-surface !text-ink-2">01 复制或截图</span>
                <span>→</span>
                <span class="chip !bg-surface !text-ink-2">02 撤回或自由拼接</span>
                <span>→</span>
                <span class="chip !bg-surface !text-ink-2">03 送入日历</span>
              </div>

              <div class="flex items-center gap-2">
                <button
                  class="btn-ghost !py-1.5 !text-[12px]"
                  :disabled="submitting"
                  @click="fileInput?.click()"
                >
                  上传图片 OCR
                </button>
                <button
                  class="btn-primary !py-1.5 !text-[12px]"
                  :disabled="submitting"
                  @click="submitPasteText"
                >
                  {{ submitting ? '识图拆解中…' : '智能拆解' }}
                </button>
                <input
                  ref="fileInput"
                  type="file"
                  accept="image/png,image/jpeg,image/webp,image/bmp"
                  class="hidden"
                  @change="handleFileSelect"
                />
              </div>
            </div>
          </div>
        </SpotlightCard>
      </section>

      <!-- 微信群直连一体化同步条 -->
      <SpotlightCard v-if="wechatChecked && wechatReady" :interactive="false" class="relative z-30 !overflow-visible rounded-[20px] px-5 py-3.5">
        <div class="flex flex-col gap-2.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-2">
              <span class="chip bg-cat-green-soft text-cat-green">微信直连已就绪</span>
              <span class="text-[13px] font-semibold text-ink">从重点微信群一键提取待办</span>
              <div class="flex flex-wrap items-center gap-1.5">
                <button
                  v-for="c in wechatChats.slice(0, 6)"
                  :key="c.username || c.chat"
                  type="button"
                  class="chip cursor-pointer transition"
                  :class="
                    wechatChatInput === c.chat
                      ? 'bg-accent text-white'
                      : 'bg-surface-2 text-ink-2 hover:bg-surface-3 hover:text-ink'
                  "
                  @click="wechatChatInput = c.chat"
                >
                  {{ c.is_group ? '[群] ' : '' }}{{ c.chat }}
                </button>
              </div>
            </div>
          </div>

          <div class="flex flex-wrap items-center gap-2.5">
            <div class="relative min-w-[210px] flex-1">
              <input
                v-model="wechatChatInput"
                type="text"
                placeholder="输入关键词筛选群聊，如 LLM"
                class="input-base w-full !py-1.5 !text-[12.5px]"
                @focus="onWechatInputFocus"
                @blur="onWechatInputBlur"
                @keydown.esc="wechatSuggestOpen = false"
                @keyup.enter="wechatSuggestOpen = false; syncWechatGroup()"
              />
              <div
                v-if="wechatSuggestOpen && (wechatSuggestions.length || wechatSearching || wechatChatInput.trim())"
                class="absolute left-0 right-0 top-full z-50 mt-1.5 max-h-60 overflow-y-auto rounded-xl border border-line-2 bg-[var(--surfaceSolid)] p-1 shadow-drawer"
              >
                <button
                  v-for="c in wechatSuggestions"
                  :key="c.username || c.chat"
                  type="button"
                  class="flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-[12.5px] text-ink-2 transition hover:bg-surface-2 hover:text-ink"
                  :class="wechatChatInput === c.chat ? 'bg-accent-soft text-accent-text' : ''"
                  @mousedown.prevent="pickWechatChat(c.chat)"
                >
                  <span class="flex min-w-0 items-center gap-1.5">
                    <span
                      class="shrink-0 rounded px-1.5 py-0.5 text-[10.5px]"
                      :class="c.is_group ? 'bg-accent-soft text-accent-text' : 'bg-surface-3 text-ink-3'"
                    >
                      {{ c.is_group ? '群' : '人' }}
                    </span>
                    <span class="truncate">{{ c.chat }}</span>
                  </span>
                  <span v-if="c.time" class="shrink-0 text-[11px] text-ink-3">{{ c.time }}</span>
                </button>
                <div
                  v-if="wechatSearching && !wechatSuggestions.length"
                  class="px-2.5 py-2 text-[12px] text-ink-3"
                >
                  正在筛选全部群聊…
                </div>
                <div
                  v-else-if="!wechatSearching && !wechatSuggestions.length && wechatChatInput.trim()"
                  class="px-2.5 py-2 text-[12px] text-ink-3"
                >
                  没有找到包含「{{ wechatChatInput.trim() }}」的群聊或联系人
                </div>
              </div>
            </div>
            <label class="flex cursor-pointer items-center gap-1.5 text-[12px] text-ink-2">
              <input v-model="wechatOnlyActionable" type="checkbox" class="rounded border-line-2 accent-accent" />
              <span>仅提通知/截止事</span>
            </label>
            <label class="flex cursor-pointer items-center gap-1.5 text-[12px] text-ink-2">
              <input v-model="wechatAutoAssign" type="checkbox" class="rounded border-line-2 accent-accent" />
              <span>有截止日直达日历</span>
            </label>
            <label
              class="flex items-center gap-1.5 text-[12px]"
              :class="wechatOnlyActionable ? 'cursor-pointer text-ink-2' : 'cursor-not-allowed text-ink-3 opacity-60'"
              title="关闭后跳过云端大模型，直接走本地规则极速整理（<1秒）"
            >
              <input
                v-model="wechatUseLlm"
                type="checkbox"
                class="rounded border-line-2 accent-accent"
                :disabled="!wechatOnlyActionable"
              />
              <span>{{ wechatUseLlm && wechatOnlyActionable ? 'AI 梳理' : '极速规则' }}</span>
            </label>
            <button
              type="button"
              class="btn-primary !py-1.5 !text-[12.5px]"
              :disabled="wechatSyncing || wechatWatchSyncing"
              @click="syncWechatGroup"
            >
              {{ wechatSyncing ? (wechatUseLlm && wechatOnlyActionable ? 'AI 梳理中（约10–25秒）…' : '提取同步中…') : '一键提取同步' }}
            </button>
            <button
              v-if="wechatWatchGroups.length"
              type="button"
              class="btn-ghost !py-1.5 !text-[12.5px]"
              :disabled="wechatSyncing || wechatWatchSyncing"
              title="立即批量拉取设置页中配置的全部关注群"
              @click="syncAllWatchedGroups"
            >
              {{ wechatWatchSyncing ? '批量拉取中…' : `拉取关注群 (${wechatWatchGroups.length})` }}
            </button>
          </div>

          <!-- 本次拉取结果明细（不随 Toast 消失，方便看清哪些进日历、哪些进待分配） -->
          <div
            v-if="wechatLastResult"
            class="mt-1 rounded-2xl border border-line bg-surface-2/80 px-4 py-3 text-[12px]"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-semibold text-ink">本次拉取「{{ wechatLastResult.chat }}」</span>
                <span class="chip bg-surface-3 text-ink-2">
                  {{ wechatLastResult.mode === 'llm' ? 'AI 智能整理' : '离线规则整理' }}
                </span>
                <span class="text-[11px] text-ink-3">{{ wechatLastResult.ranAt }}</span>
              </div>
              <div class="flex flex-wrap items-center gap-1.5">
                <button
                  v-if="wechatLastResult.assigned_count > 0"
                  type="button"
                  class="chip cursor-pointer bg-cat-green-soft text-cat-green transition hover:opacity-85"
                  @click="router.push({ name: 'calendar' })"
                >
                  去日历查看 →
                </button>
                <button
                  v-if="wechatLastResult.assigned_count > 0"
                  type="button"
                  class="chip cursor-pointer bg-surface-3 text-ink-2 transition hover:text-ink"
                  @click="captures.load('assigned')"
                >
                  看已分配
                </button>
                <button
                  type="button"
                  class="rounded-lg px-1.5 py-0.5 text-[11px] text-ink-3 transition hover:bg-surface-3 hover:text-ink"
                  @click="wechatLastResult = null"
                >
                  收起
                </button>
              </div>
            </div>

            <div class="mt-2 flex flex-wrap items-center gap-1.5 text-[11.5px]">
              <button
                type="button"
                class="chip cursor-pointer transition"
                :class="wechatDetailTab === 'all' ? 'bg-accent text-white ring-1 ring-accent' : 'bg-surface text-ink-2 hover:bg-surface-3'"
                @click="selectPullTab('all')"
              >
                扫描 {{ wechatLastResult.fetched_count }} 条
              </button>
              <button
                type="button"
                class="chip cursor-pointer transition"
                :class="wechatDetailTab === 'filtered' ? 'bg-ink text-surface ring-1 ring-ink' : 'bg-surface text-ink-3 hover:bg-surface-3'"
                @click="selectPullTab('filtered')"
              >
                过滤闲聊 {{ wechatLastResult.filtered_count }} 条
              </button>
              <button
                type="button"
                class="chip cursor-pointer transition"
                :class="wechatDetailTab === 'skipped' ? 'bg-soon-soft text-soon ring-1 ring-soon/60' : 'bg-surface text-ink-3 hover:bg-surface-3'"
                @click="selectPullTab('skipped')"
              >
                跳过重复 {{ wechatLastResult.skipped_duplicates }} 条
              </button>
              <button
                type="button"
                class="chip cursor-pointer transition"
                :class="wechatDetailTab === 'pending' ? 'bg-accent text-white ring-1 ring-accent' : 'bg-accent-soft text-accent-text hover:opacity-85'"
                @click="selectPullTab('pending')"
              >
                待分配 +{{ wechatLastResult.pending_added_count }}
              </button>
              <button
                type="button"
                class="chip cursor-pointer transition"
                :class="wechatDetailTab === 'assigned' ? 'bg-cat-green text-white ring-1 ring-cat-green' : 'bg-cat-green-soft text-cat-green hover:opacity-85'"
                @click="selectPullTab('assigned')"
              >
                直达日历 +{{ wechatLastResult.assigned_count }}
              </button>
              <button
                v-if="wechatDetailTab !== 'created' && (wechatLastResult.created_count || 0) > 0"
                type="button"
                class="ml-1 cursor-pointer text-[11px] text-ink-3 underline-offset-2 hover:text-ink hover:underline"
                @click="wechatDetailTab = 'created'"
              >
                回到新增
              </button>
              <span v-else class="ml-1 text-[11px] text-ink-3">点击标签查看对应明细</span>
            </div>

            <div v-if="wechatLastResult.group_results?.length > 1" class="mt-2 flex flex-wrap gap-1.5 text-[11px]">
              <span
                v-for="gr in wechatLastResult.group_results"
                :key="gr.chat"
                class="chip"
                :class="gr.ok ? 'bg-surface text-ink-2' : 'bg-urgent-soft text-urgent'"
              >
                {{ gr.ok ? `${gr.chat}：+${gr.created_count}（重复 ${gr.skipped_duplicates}）` : `${gr.chat}：失败` }}
              </span>
            </div>

            <div v-if="pullTraceRows.length" class="mt-2.5 grid max-h-60 gap-1.5 overflow-y-auto pr-0.5">
              <div
                v-for="row in pullTraceRows"
                :key="row.key"
                class="flex flex-wrap items-center gap-2 rounded-xl border border-line/70 bg-surface/80 px-3 py-1.5"
              >
                <span
                  class="chip shrink-0 text-[11px]"
                  :class="
                    row.kind === 'assigned'
                      ? 'bg-cat-green-soft text-cat-green'
                      : row.kind === 'pending'
                        ? 'bg-accent-soft text-accent-text'
                        : row.kind === 'skipped'
                          ? 'bg-soon-soft text-soon'
                          : 'bg-surface-2 text-ink-3'
                  "
                >
                  {{ row.badge }}
                </span>
                <span v-if="row.tag" class="chip shrink-0 bg-surface-2 text-[11px] text-ink-3">
                  {{ row.tag }}
                </span>
                <span v-if="row.meta" class="shrink-0 text-[10.5px] text-ink-3">
                  {{ row.meta }}
                </span>
                <span class="min-w-0 flex-1 truncate text-[12px] text-ink">
                  {{ row.text }}
                </span>
              </div>
            </div>
            <p v-else class="mt-2 text-[11.5px] text-ink-3">
              当前分类下没有消息。
            </p>
          </div>
        </div>
      </SpotlightCard>

      <div
        v-else-if="wechatChecked && !wechatReady"
        class="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-line bg-surface-2 px-4 py-2.5 text-[12px] text-ink-3"
      >
        <span>微信直连尚未开启或未初始化：仍可用上方剪贴板/截图捕获，或开启直连后一键拉取群任务。</span>
        <button
          type="button"
          class="chip cursor-pointer bg-surface-3 text-ink-2 transition hover:text-ink"
          @click="router.push({ name: 'settings' })"
        >
          去设置页启用
        </button>
      </div>

      <!-- 状态分段控制条 -->
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="glass-stage flex items-center gap-1 rounded-2xl p-1">
          <button
            v-for="tab in [
              { key: 'pending', label: `待分配 (${captures.pendingCount})` },
              { key: 'retracted', label: '已撤回' },
              { key: 'assigned', label: '已分配' },
            ]"
            :key="tab.key"
            class="rounded-xl px-4 py-1.5 text-[12.5px] font-medium transition-all"
            :class="
              captures.statusFilter === tab.key
                ? 'bg-accent text-white shadow-sm'
                : 'text-ink-2 hover:text-ink'
            "
            @click="captures.load(tab.key)"
          >
            {{ tab.label }}
          </button>
        </div>

        <div v-if="isPendingTab && captures.items.length" class="flex flex-wrap items-center gap-2 text-[12px] text-ink-3">
          <button
            class="chip cursor-pointer bg-surface-2 text-ink-2 transition hover:bg-surface-3 hover:text-ink"
            @click="toggleSelectAll"
          >
            {{ allSelected ? '取消全选' : '全选本页' }}
          </button>
          <button
            class="chip cursor-pointer bg-surface-2 text-urgent transition hover:bg-urgent-soft"
            title="撤回最近一条截取 (桌面热键 Ctrl+Alt+X)"
            @click="retractLatest"
          >
            撤回最新一条
          </button>
          <span class="hidden sm:inline">勾选卡片左上角圆点可按偏好拼成一个任务</span>
        </div>
      </div>

      <!-- 空状态展示台 -->
      <SpotlightCard v-if="!captures.items.length" :interactive="false" class="rounded-[26px] py-16 text-center">
        <div class="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-accent-soft text-accent-text">
          <svg class="h-6 w-6" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <rect x="3" y="3" width="18" height="18" rx="4" />
            <path d="M9 12l2 2 4-4" />
          </svg>
        </div>
        <h2 class="display-title mt-4 text-[16px] font-semibold text-ink">
          {{
            isPendingTab
              ? '待分配工作台已清空'
              : captures.statusFilter === 'retracted'
                ? '暂无已撤回的卡片'
                : '还没有已分配记录'
          }}
        </h2>
        <p class="mx-auto mt-1.5 max-w-md text-[12.5px] text-ink-3">
          开启左上角声呐雷达，去微信群复制一条消息或截张长图，它会自动变成卡片在这里等待你的编排。
        </p>
      </SpotlightCard>

      <!-- 两列响应式 Bento 任务网格 -->
      <TransitionGroup
        name="spring-list"
        tag="div"
        class="grid grid-cols-1 gap-4 lg:grid-cols-2"
      >
        <SpotlightCard
          v-for="(item, index) in captures.items"
          :key="item.id"
          class="flex min-w-0 flex-col justify-between rounded-[22px] p-5"
          :class="selectedIds.includes(item.id) && 'ring-2 ring-accent'"
        >
          <div class="flex h-full flex-col justify-between">
            <div>
              <!-- 顶部标签行 -->
              <div class="flex flex-wrap items-center gap-2">
                <button
                  v-if="isPendingTab"
                  type="button"
                  class="flex h-5 w-5 flex-none items-center justify-center rounded-full border-2 transition-all active:scale-90"
                  :class="
                    selectedIds.includes(item.id)
                      ? 'border-accent bg-accent text-white shadow-sm'
                      : 'border-line-2 bg-surface-2 hover:border-accent'
                  "
                  title="勾选以合并"
                  @click="toggleSelect(item.id)"
                >
                  <svg
                    v-if="selectedIds.includes(item.id)"
                    class="h-3 w-3"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="3"
                  >
                    <polyline points="20 6 9 17 4 12" />
                  </svg>
                </button>

                <span class="chip bg-accent-soft text-accent-text">任务 {{ index + 1 }}</span>
                <span class="chip" :class="categoryStyle(item.suggested_category).tag">
                  {{ item.suggested_category }}
                </span>
                <span class="chip bg-surface-3 text-ink-2">{{ item.source_label }}</span>
                <span v-if="item.deadline" class="chip bg-cat-amber-soft text-cat-amber">
                  截止 {{ item.deadline }}
                </span>

                <div v-if="isPendingTab" class="ml-auto flex items-center gap-1">
                  <button
                    v-if="system.llmConfigured"
                    class="rounded-full px-2 py-0.5 text-[11.5px] text-accent-text transition hover:bg-accent-soft"
                    :disabled="refiningId === item.id"
                    title="调用已配置的大模型精炼标题、截止时间与分类"
                    @click="doRefine(item)"
                  >
                    {{ refiningId === item.id ? '提炼中…' : '✦ AI 提炼' }}
                  </button>
                  <button
                    class="rounded-full px-2 py-0.5 text-[11.5px] text-ink-3 transition hover:bg-surface-3 hover:text-ink"
                    @click="ensureDraft(item).editing = !ensureDraft(item).editing"
                  >
                    编辑
                  </button>
                  <button
                    class="rounded-full px-2 py-0.5 text-[11.5px] text-urgent transition hover:bg-urgent-soft"
                    @click="doRetract(item)"
                  >
                    撤回
                  </button>
                </div>
              </div>

              <!-- 主体与 Mac 风格截图框 -->
              <div class="mt-3.5 flex gap-4">
                <div class="min-w-0 flex-1">
                  <div v-if="ensureDraft(item).editing" class="space-y-2">
                    <input v-model="ensureDraft(item).title" type="text" class="field font-medium" />
                    <textarea v-model="ensureDraft(item).content" rows="4" class="field" />
                    <div class="flex gap-2">
                      <button class="btn-primary !py-1.5 !text-[12px]" @click="saveEdit(item)">
                        保存
                      </button>
                      <button
                        class="btn-ghost !py-1.5 !text-[12px]"
                        @click="ensureDraft(item).editing = false"
                      >
                        取消
                      </button>
                    </div>
                  </div>

                  <template v-else>
                    <h3 class="display-title text-[16px] font-semibold leading-snug text-ink">
                      {{ item.title }}
                    </h3>
                    <div v-if="item.content" class="mt-2">
                      <p
                        class="whitespace-pre-wrap break-words text-[13px] leading-relaxed text-ink-2"
                        :class="!expandedIds[item.id] && 'line-clamp-4'"
                      >
                        {{ item.content }}
                      </p>
                      <button
                        v-if="item.content.length > 130 || item.content.split('\n').length > 4"
                        class="mt-1 text-[12px] font-medium text-accent-text hover:underline"
                        @click="expandedIds[item.id] = !expandedIds[item.id]"
                      >
                        {{ expandedIds[item.id] ? '收起内容' : '展开全部' }}
                      </button>
                    </div>
                  </template>
                </div>

                <div v-if="item.image_paths?.length" class="flex flex-none flex-col items-end gap-2">
                  <button
                    v-for="img in item.image_paths.slice(0, 2)"
                    :key="img"
                    class="group/img relative overflow-hidden rounded-xl border border-line-2 bg-surface-2 shadow-sm transition hover:border-accent"
                    @click="previewImage = `/api/captures/media/${img}`"
                  >
                    <img
                      :src="`/api/captures/media/${img}`"
                      alt="截图"
                      class="h-24 w-32 object-cover transition duration-300 group-hover/img:scale-105"
                    />
                    <span
                      class="absolute inset-x-0 bottom-0 bg-black/60 py-0.5 text-center text-[10px] text-white opacity-0 transition group-hover/img:opacity-100"
                    >
                      放大查看
                    </span>
                  </button>
                  <button
                    v-if="isPendingTab"
                    class="chip cursor-pointer bg-surface-3 text-ink-2 transition hover:bg-accent-soft hover:text-accent-text"
                    :disabled="reocringId === item.id"
                    @click="doReocr(item)"
                  >
                    {{ reocringId === item.id ? '识别中…' : '重识文字' }}
                  </button>
                </div>
              </div>
            </div>

            <!-- 底部快速指派条 -->
            <div
              v-if="isPendingTab"
              class="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3.5"
            >
              <div class="flex flex-wrap items-center gap-1.5">
                <button
                  class="rounded-lg px-2.5 py-1 text-[11.5px] font-medium transition"
                  :class="
                    ensureDraft(item).task_date === todayOffset(0)
                      ? 'bg-accent-soft text-accent-text'
                      : 'bg-surface-2 text-ink-2 hover:text-ink'
                  "
                  @click="ensureDraft(item).task_date = todayOffset(0)"
                >
                  今天
                </button>
                <button
                  class="rounded-lg px-2.5 py-1 text-[11.5px] font-medium transition"
                  :class="
                    ensureDraft(item).task_date === todayOffset(1)
                      ? 'bg-accent-soft text-accent-text'
                      : 'bg-surface-2 text-ink-2 hover:text-ink'
                  "
                  @click="ensureDraft(item).task_date = todayOffset(1)"
                >
                  明天
                </button>
                <input
                  v-model="ensureDraft(item).task_date"
                  type="date"
                  class="rounded-lg border border-line bg-surface-2 px-2 py-1 text-[11.5px] text-ink outline-none focus:border-accent"
                />
                <label class="ml-1 flex cursor-pointer items-center gap-1 text-[11.5px] text-ink-3">
                  <input
                    v-model="ensureDraft(item).also_add_to_inbox"
                    type="checkbox"
                    class="accent-[var(--accent)]"
                  />
                  <span>入收件箱</span>
                </label>
              </div>

              <button class="btn-primary !py-1.5 !text-[12px]" @click="doAssign(item)">
                放入日历 →
              </button>
            </div>

            <div
              v-else-if="item.status === 'retracted'"
              class="mt-4 flex justify-end border-t border-line pt-3"
            >
              <button class="btn-primary !py-1.5 !text-[12px]" @click="doRestore(item)">
                恢复到待分配池
              </button>
            </div>
          </div>
        </SpotlightCard>
      </TransitionGroup>
    </div>

    <!-- 底部灵动悬浮操作岛 -->
    <transition name="dock-up">
      <div
        v-if="isPendingTab && selectedIds.length >= 1"
        class="glass-stage fixed bottom-6 left-1/2 z-40 flex -translate-x-1/2 items-center gap-3 rounded-2xl px-4 py-2.5 shadow-drawer"
      >
        <span class="text-[13px] font-medium text-ink">
          已选中 <strong class="tnum text-accent-text">{{ selectedIds.length }}</strong> 项
        </span>
        <button
          class="btn-primary !py-1.5 !text-[12.5px]"
          :disabled="selectedIds.length < 2"
          @click="openMergeModal"
        >
          ✨ 拼成一个任务
        </button>
        <button
          class="btn-ghost !border-urgent !py-1.5 !text-[12.5px] !text-urgent"
          @click="retractSelected"
        >
          批量撤回
        </button>
        <button class="btn-quiet !px-2.5 !py-1 !text-[12px]" @click="selectedIds = []">
          取消
        </button>
      </div>
    </transition>

    <!-- 拼图工坊弹窗 -->
    <div
      v-if="mergeOpen"
      class="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4 backdrop-blur-md"
      @click.self="mergeOpen = false"
    >
      <div class="glass-stage flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-[26px] shadow-drawer">
        <div class="flex items-center justify-between border-b border-line px-6 py-4">
          <div>
            <h2 class="display-title text-[16.5px] font-bold text-ink">按你的喜好拼成一个任务</h2>
            <p class="mt-0.5 text-[12px] text-ink-3">挑个最合适的主标题，上下调整拼接顺序</p>
          </div>
          <button class="btn-quiet !h-8 !w-8 !p-0" @click="mergeOpen = false">✕</button>
        </div>

        <div class="flex-1 space-y-4 overflow-y-auto p-6">
          <div>
            <div class="mb-2 text-[12px] font-semibold text-ink-2">拼接顺序</div>
            <div class="space-y-2">
              <div
                v-for="(it, idx) in mergeItems"
                :key="it.id"
                class="flex items-center gap-2 rounded-xl border border-line bg-surface-2 px-3.5 py-2 text-[12.5px]"
              >
                <span class="chip bg-accent-soft text-accent-text">#{{ idx + 1 }}</span>
                <span class="flex-1 truncate text-ink">{{ it.title }}</span>
                <button
                  class="btn-quiet !px-2 !py-0.5 !text-[11.5px]"
                  :disabled="idx === 0"
                  @click="moveMergeItem(idx, -1)"
                >
                  上移
                </button>
                <button
                  class="btn-quiet !px-2 !py-0.5 !text-[11.5px]"
                  :disabled="idx === mergeOrderedIds.length - 1"
                  @click="moveMergeItem(idx, 1)"
                >
                  下移
                </button>
              </div>
            </div>
          </div>

          <div>
            <div class="mb-1.5 flex flex-wrap items-center gap-1.5 text-[12px] font-semibold text-ink-2">
              <span>合并标题</span>
              <button
                v-for="(it, idx) in mergeItems"
                :key="`t-${it.id}`"
                class="chip cursor-pointer bg-surface-3 text-ink-2 transition hover:bg-accent-soft hover:text-accent-text"
                @click="mergeForm.title = it.title"
              >
                用第 {{ idx + 1 }} 条
              </button>
              <button
                class="chip cursor-pointer bg-surface-3 text-ink-2 transition hover:bg-accent-soft hover:text-accent-text"
                @click="mergeForm.title = mergeItems.map((x) => x.title).join(' + ')"
              >
                标题相加
              </button>
            </div>
            <input v-model="mergeForm.title" type="text" class="field" />
          </div>

          <div>
            <div class="mb-1.5 text-[12px] font-semibold text-ink-2">拼接正文</div>
            <textarea v-model="mergeForm.content" rows="5" class="field" />
          </div>

          <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div>
              <div class="mb-1 text-[12px] text-ink-2">日期</div>
              <input v-model="mergeForm.deadline" type="date" class="field" />
            </div>
            <div>
              <div class="mb-1 text-[12px] text-ink-2">时间</div>
              <input v-model="mergeForm.due_time" type="time" class="field" />
            </div>
            <div>
              <div class="mb-1 text-[12px] text-ink-2">分类</div>
              <select v-model="mergeForm.category" class="field">
                <option v-for="c in CATEGORIES" :key="c" :value="c">{{ c }}</option>
              </select>
            </div>
          </div>

          <div v-if="mergeImages.length" class="flex flex-wrap gap-2">
            <img
              v-for="img in mergeImages"
              :key="img"
              :src="`/api/captures/media/${img}`"
              class="h-16 rounded-xl border border-line object-cover"
              alt="保留截图"
            />
          </div>
        </div>

        <div class="flex items-center justify-end gap-2 border-t border-line px-6 py-4">
          <button class="btn-ghost" @click="mergeOpen = false">取消</button>
          <button class="btn-primary" @click="confirmMerge">确认拼成一个任务</button>
        </div>
      </div>
    </div>

    <div
      v-if="previewImage"
      class="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-6 backdrop-blur-md"
      @click="previewImage = ''"
    >
      <img :src="previewImage" class="max-h-[88vh] max-w-[90vw] rounded-2xl shadow-2xl" alt="原图" />
    </div>
  </div>
</template>
