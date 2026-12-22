<script setup>
/**
 * 可视化选择器 —— 站点改版时不用改代码就能修复抓取。
 *
 * =====================================================================
 * 工作流
 * =====================================================================
 *
 *   1. 拿到 HTML（从信息源抓，或直接粘贴页面源码）
 *   2. 点「自动识别」→ 后端推荐一套选择器
 *   3. 看右边的预览：解析出几条、字段对不对
 *   4. 哪里不对，点那一行的 📍 进入点选模式，然后在左边页面上点正确的元素
 *   5. 确认无误后保存到信息源的 config
 *
 * 「自动识别」是关键 —— 它把"从零配置 8 个选择器"变成"微调"。
 * 实测在真实公文通列表页上，它能直接恢复全部 20 条。
 */
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { previewSelectors, suggestSelectors, fetchSourceHtml } from '@/api/sources'
import { useUiStore } from '@/stores/ui'
import { buildSrcdoc } from '@/utils/picker'
import Mascot from './Mascot.vue'

const props = defineProps({
  source: { type: Object, required: true },
})
const emit = defineEmits(['close', 'saved'])

const ui = useUiStore()

/** 可点选的字段。顺序即界面顺序。 */
const FIELDS = [
  { key: 'container', label: '列表容器', hint: '包含所有条目的元素，通常是 ul' },
  { key: 'item', label: '条目', hint: '单条通知的元素，通常是 li' },
  { key: 'title_link', label: '标题链接', hint: '条目里的 a，读它的 title 属性' },
  { key: 'date', label: '日期', hint: '发布日期所在元素' },
  { key: 'department', label: '发布单位', hint: '如「教务部」' },
  { key: 'category', label: '栏目', hint: '站点自带分类，如「科研」' },
  { key: 'attachment', label: '附件标志', hint: '有附件的条目里会出现，通常是 img' },
]

const html = ref('')
const pasteText = ref('')
const selectors = ref({})
const preview = ref(null)
const suggestInfo = ref(null)
const picking = ref('')            // 正在点选的字段
const loading = ref(false)
const suggestBusy = ref(false)
const iframeRef = ref(null)
const srcdoc = ref('')

const hasHtml = computed(() => html.value.length > 0)
const rows = computed(() => preview.value?.items || [])
const count = computed(() => preview.value?.count ?? 0)

/** 预览状态：一眼看出"配好了没有"。 */
const health = computed(() => {
  if (!hasHtml.value) return { tone: 'muted', text: '还没有页面内容' }
  if (!preview.value) return { tone: 'muted', text: '正在预览…' }
  if (count.value === 0) {
    return { tone: 'bad', text: '解析出 0 条 —— 选择器不对，或这段 HTML 不是列表页' }
  }
  if (count.value < 5) {
    return { tone: 'warn', text: `只解析出 ${count.value} 条，可能漏了` }
  }
  return { tone: 'ok', text: `解析出 ${count.value} 条` }
})

// ---------------------------------------------------------------------
// HTML 来源
// ---------------------------------------------------------------------
async function grabFromSource() {
  loading.value = true
  try {
    const res = await fetchSourceHtml(props.source.id)
    setHtml(res.html)
    ui.success(`已获取页面（${(res.bytes / 1024).toFixed(0)} KB）`)
  } catch (e) {
    // 抓不到很正常（没登录/被拦），引导用户改用粘贴
    ui.warn(e.message || '抓取失败，可以改为粘贴页面源码')
  } finally {
    loading.value = false
  }
}

function onPasteFile(ev) {
  const file = ev.target.files?.[0]
  if (!file) return
  const reader = new FileReader()
  reader.onload = () => setHtml(String(reader.result || ''))
  reader.readAsText(file, 'utf-8')
}

function setHtml(text) {
  html.value = String(text || '')
  suggestInfo.value = null
  preview.value = null
  selectors.value = {}
  picking.value = ''
  // srcdoc 只在这里算一次 —— 每次改选择器都重算会让 iframe 重载
  srcdoc.value = buildSrcdoc(html.value)
  nextTick(() => maybeSuggest())
}

/** 退回"没有内容"的引导页，换一段 HTML。 */
function resetHtml() {
  html.value = ''
  pasteText.value = ''
  selectors.value = {}
  preview.value = null
  suggestInfo.value = null
  picking.value = ''
  srcdoc.value = ''
}

// ---------------------------------------------------------------------
// 自动识别
// ---------------------------------------------------------------------
async function maybeSuggest() {
  if (!hasHtml.value) return
  suggestBusy.value = true
  try {
    const res = await suggestSelectors({
      html: html.value,
      baseUrl: props.source.url || '',
    })
    suggestInfo.value = res
    if (res.ok) {
      selectors.value = { ...(res.selectors || {}) }
      await runPreview()
    }
  } catch (e) {
    ui.error(`自动识别失败：${e.message}`)
  } finally {
    suggestBusy.value = false
  }
}

// ---------------------------------------------------------------------
// 预览
// ---------------------------------------------------------------------
let previewTimer = null

async function runPreview() {
  if (!hasHtml.value) return
  clearTimeout(previewTimer)
  previewTimer = setTimeout(async () => {
    loading.value = true
    try {
      preview.value = await previewSelectors({
        html: html.value,
        selectors: selectors.value,
        baseUrl: props.source.url || '',
      })
    } catch (e) {
      preview.value = { count: 0, items: [], diagnostics: e.message }
      ui.error(`预览失败：${e.message}`)
    } finally {
      loading.value = false
    }
  }, 220)
}

// 选择器一改就重新预览
watch(
  () => JSON.stringify(selectors.value),
  () => {
    if (hasHtml.value) runPreview()
  }
)

// ---------------------------------------------------------------------
// 点选
// ---------------------------------------------------------------------
function startPicking(fieldKey) {
  if (!hasHtml.value) {
    ui.warn('先获取或粘贴页面内容')
    return
  }
  picking.value = picking.value === fieldKey ? '' : fieldKey
  notifyIframe()
}

function notifyIframe() {
  const win = iframeRef.value?.contentWindow
  if (!win) return
  win.postMessage(
    {
      type: 'config',
      item: selectors.value.item || '',
      field: picking.value,
    },
    '*'
  )
  // 点选时把左上角的提示放大一点，避免用户忘了自己在点哪个字段
}

let onMessage = null

function handleMessage(e) {
  const d = e.data || {}
  if (d.type === 'ready') {
    notifyIframe()
    return
  }
  if (d.type !== 'pick') return

  if (d.mode === 'structure') {
    if (d.container) selectors.value = { ...selectors.value, container: d.container }
    if (d.item) selectors.value = { ...selectors.value, item: d.item }
    ui.info(`已设置容器与条目（${d.count} 个条目）`)
  } else if (d.field) {
    if (d.field === 'container' || d.field === 'item') {
      selectors.value = { ...selectors.value, [d.field]: d.selector }
    } else {
      selectors.value = { ...selectors.value, [d.field]: d.selector }
    }
    ui.info(`已设置「${labelOf(d.field)}」`)
  }
  picking.value = ''
  notifyIframe()
}

function labelOf(key) {
  return FIELDS.find((f) => f.key === key)?.label || key
}

// ---------------------------------------------------------------------
// 保存
// ---------------------------------------------------------------------
function save() {
  if (!count.value) {
    ui.warn('当前选择器解析出 0 条，保存了也用不了')
    return
  }
  emit('saved', { ...selectors.value })
}

// ---------------------------------------------------------------------
// 生命周期
// ---------------------------------------------------------------------
watch(iframeRef, (el) => {
  if (!el) return
  // sandbox iframe 的 message 事件冒泡到 window
  onMessage = handleMessage
  window.addEventListener('message', onMessage)
})

onBeforeUnmount(() => {
  clearTimeout(previewTimer)
  if (onMessage) window.removeEventListener('message', onMessage)
})

function onIframeLoad() {
  notifyIframe()
}
</script>

<template>
  <div class="fixed inset-0 z-[260] flex flex-col bg-canvas">
    <!-- 顶栏 -->
    <header
      class="flex flex-none flex-wrap items-center gap-2.5 border-b border-line
             bg-surface px-4 py-2.5"
    >
      <div class="h-7 w-7 flex-none">
        <Mascot state="idle" />
      </div>
      <div class="min-w-0">
        <div class="text-[13.5px] font-semibold text-ink">可视化选择器</div>
        <div class="truncate text-[11px] text-ink-3">
          {{ source.name }} · 站点改版时用它修好抓取，不用改代码
        </div>
      </div>

      <div class="flex-1" />

      <button class="btn-ghost !py-1.5 !text-[12.5px]" :disabled="loading" @click="grabFromSource">
        {{ loading ? '获取中…' : '从信息源抓取' }}
      </button>

      <button
        class="btn-ghost !py-1.5 !text-[12.5px]"
        :title="hasHtml ? '换一段页面内容' : '改为粘贴或打开文件'"
        @click="resetHtml"
      >
        {{ hasHtml ? '换一段 HTML' : '粘贴 / 打开 HTML' }}
      </button>

      <button class="btn-primary !py-1.5 !text-[12.5px]" :disabled="!count" @click="save">
        保存选择器
      </button>

      <button class="btn-quiet !px-2 !py-1.5" title="关闭" @click="emit('close')">✕</button>
    </header>

    <!-- 没有内容时的引导 -->
    <div v-if="!hasHtml" class="flex flex-1 items-start justify-center overflow-y-auto p-8">
      <div class="w-full max-w-[560px]">
        <div class="mb-4 flex justify-center"><div class="h-12 w-12"><Mascot state="idle" /></div></div>
        <h2 class="mb-2 text-center text-[15px] font-semibold text-ink">先给它一段页面内容</h2>
        <p class="mb-5 text-center text-[12.5px] leading-relaxed text-ink-3">
          在通知列表页按 <kbd class="rounded border border-line bg-surface-2 px-1">Ctrl</kbd>+<kbd class="rounded border border-line bg-surface-2 px-1">U</kbd>
          打开源码 → 全选复制 → 粘贴到下面。<br />
          也可以点「从信息源抓取」，但需要已登录。
        </p>

        <textarea
          v-model="pasteText"
          rows="8"
          class="field resize-y font-mono !text-[11.5px] leading-relaxed"
          placeholder="把页面源码粘贴到这里…（也可以只粘列表区域的 HTML）"
        />

        <div class="mt-3 flex flex-wrap items-center gap-2.5">
          <button
            class="btn-primary"
            :disabled="!pasteText.trim()"
            @click="setHtml(pasteText)"
          >
            用这段 HTML
          </button>
          <label class="btn-ghost cursor-pointer">
            打开 .html 文件
            <input type="file" accept=".html,.htm,.txt" class="hidden" @change="onPasteFile" />
          </label>
          <button class="btn-ghost" :disabled="loading" @click="grabFromSource">
            {{ loading ? '获取中…' : '从信息源抓取' }}
          </button>
        </div>

        <p class="mt-4 text-[11px] leading-relaxed text-ink-3">
          页面里的脚本会被全部剥离，只保留结构 —— 所以在这里点选是安全的。
        </p>
      </div>
    </div>

    <!-- 主体 -->
    <div v-else class="flex min-h-0 flex-1">
      <!-- 左：页面 -->
      <div class="relative min-w-0 flex-1 bg-surface-2">
        <iframe
          ref="iframeRef"
          :srcdoc="srcdoc"
          sandbox="allow-scripts"
          class="h-full w-full border-0 bg-white"
          title="页面预览"
          @load="onIframeLoad"
        />

        <!-- 点选提示 -->
        <div
          v-if="picking"
          class="pointer-events-none absolute left-3 top-3 rounded-lg bg-accent px-3 py-2
                 text-[12px] font-medium text-white shadow-drawer"
        >
          正在点选「{{ labelOf(picking) }}」—— 在页面上点正确的元素
        </div>
      </div>

      <!-- 右：配置 + 预览 -->
      <aside class="flex w-[380px] flex-none flex-col border-l border-line bg-surface">
        <!-- 状态 -->
        <div class="flex-none border-b border-line px-3.5 py-2.5">
          <div class="flex items-center gap-2">
            <span
              class="h-2 w-2 flex-none rounded-full"
              :class="{
                'bg-ok': health.tone === 'ok',
                'bg-soon': health.tone === 'warn',
                'bg-urgent': health.tone === 'bad',
                'bg-ink-3': health.tone === 'muted',
              }"
            />
            <span class="text-[12.5px] text-ink-2">{{ health.text }}</span>
          </div>
          <p v-if="suggestInfo?.notes" class="mt-1 text-[11px] leading-snug text-ink-3">
            {{ suggestInfo.notes }}
          </p>
        </div>

        <!-- 字段 -->
        <div class="min-h-0 flex-1 overflow-y-auto px-3.5 py-3">
          <div
            v-for="f in FIELDS"
            :key="f.key"
            class="mb-2 rounded-lg border px-2.5 py-2 transition"
            :class="picking === f.key ? 'border-accent bg-accent-soft' : 'border-line'"
          >
            <div class="mb-1 flex items-center gap-2">
              <span class="text-[12px] font-medium text-ink-2">{{ f.label }}</span>
              <div class="flex-1" />
              <button
                class="rounded px-1.5 py-0.5 text-[11px] transition"
                :class="picking === f.key
                  ? 'bg-accent text-white'
                  : 'text-ink-3 hover:bg-surface-3 hover:text-accent'"
                @click="startPicking(f.key)"
              >
                {{ picking === f.key ? '点选中…' : '📍 点选' }}
              </button>
            </div>
            <input
              :value="selectors[f.key] || ''"
              class="w-full rounded border border-line bg-surface-2 px-2 py-1
                     font-mono text-[11.5px] outline-none focus:border-accent"
              :placeholder="f.hint"
              @input="selectors = { ...selectors, [f.key]: $event.target.value }"
            />
          </div>
        </div>

        <!-- 预览表 -->
        <div class="flex h-[240px] flex-none flex-col border-t border-line">
          <div class="flex items-center gap-2 px-3.5 py-2">
            <span class="text-[11px] font-semibold uppercase tracking-wide text-ink-3">
              解析预览
            </span>
            <span class="tnum text-[11px] text-ink-3">{{ count }} 条</span>
          </div>
          <div class="min-h-0 flex-1 overflow-y-auto px-3.5 pb-3">
            <div v-if="!rows.length" class="py-6 text-center text-[11.5px] text-ink-3">
              没有解析出任何条目
            </div>
            <div
              v-for="(r, i) in rows.slice(0, 12)"
              :key="i"
              class="border-b border-line py-1.5 last:border-0"
            >
              <div class="truncate text-[11.5px] font-medium text-ink-2" :title="r.title">
                {{ r.title }}
              </div>
              <div class="mt-0.5 flex flex-wrap gap-x-2 text-[10.5px] text-ink-3">
                <span v-if="r.publish_date" class="tnum">{{ r.publish_date }}</span>
                <span v-if="r.site_category">{{ r.site_category }}</span>
                <span v-if="r.department" class="truncate">{{ r.department }}</span>
                <span v-if="r.has_attachment">📎</span>
                <span v-if="!r.url" class="text-soon">无链接</span>
              </div>
            </div>
          </div>
        </div>
      </aside>
    </div>
  </div>
</template>
