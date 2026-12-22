<script setup>
/**
 * 信息源管理。
 *
 * 本期只支持博达 CMS（`parser=boda_cms`）—— 但表单保留 fetcher/parser 字段，
 * 因为博达是全国高校通用系统，加源时不需要改代码（见 DESIGN.md 3.7）。
 */
import { computed, onMounted, ref } from 'vue'
import SelectorPicker from '@/components/SelectorPicker.vue'
import SpotlightCard from '@/components/SpotlightCard.vue'
import { useSourcesStore } from '@/stores/sources'
import { useSystemStore } from '@/stores/system'
import { useUiStore } from '@/stores/ui'
import { healthStyle } from '@/utils/health'

const sources = useSourcesStore()
const system = useSystemStore()
const ui = useUiStore()

const editing = ref(null)
const saving = ref(false)
/** 正在用可视化选择器编辑的信息源；null 表示没打开。 */
const pickerSource = ref(null)

function openPicker(source) {
  pickerSource.value = source
}

/**
 * 选择器确认后保存到信息源的 config。
 *
 * 存进 `config.selectors` —— 同步服务里的 `build_parser(source.config)`
 * 会读这个字段。不存的话，界面上配好了但实际抓取还在用默认选择器。
 */
async function onSelectorsSaved(selectors) {
  const src = pickerSource.value
  if (!src) return
  try {
    await sources.update(src.id, {
      config: { ...(src.config || {}), selectors },
    })
    ui.success('选择器已保存，下次同步起生效')
    pickerSource.value = null
  } catch (e) {
    ui.error(`保存失败：${e.message}`)
  }
}

const PARSERS = [
  { key: 'boda_cms', label: '博达 CMS（高校公文通通用）' },
]

const FETCHERS = [
  { key: 'playwright', label: 'Playwright 浏览器（需登录 / 有反爬时用）' },
  { key: 'httpx', label: 'HTTP 直连（无反爬的站点，更快）' },
]

function blank() {
  return {
    id: null,
    name: '',
    url: '',
    fetcher: 'playwright',
    parser: 'boda_cms',
    requires_login: true,
    sync_interval: 120,
    page_interval: 2.5,
    config: { initial_backfill_pages: 10 },
  }
}

function edit(source) {
  editing.value = JSON.parse(JSON.stringify(source))
  if (!editing.value.config) editing.value.config = {}
}

async function save() {
  if (!editing.value) return
  saving.value = true
  try {
    const isNew = !editing.value.id
    await sources.save(editing.value)
    ui.success(isNew ? '信息源已创建' : '信息源已保存')
    editing.value = null
    system.refresh()
  } catch (e) {
    ui.error(`保存失败：${e.message}`)
  } finally {
    saving.value = false
  }
}

async function toggleEnabled(source) {
  try {
    await sources.update(source.id, { enabled: !source.enabled })
    ui.success(source.enabled ? '已停用' : '已启用')
  } catch (e) {
    ui.error(`操作失败：${e.message}`)
  }
}

async function remove(source) {
  if (!window.confirm(`删除信息源「${source.name}」？\n该源下已抓取的通知也会一并删除，且无法恢复。`)) {
    return
  }
  try {
    await sources.remove(source.id)
    ui.success('已删除')
  } catch (e) {
    ui.error(`删除失败：${e.message}`)
  }
}

const totalNotices = computed(() => system.noticeTotal)

onMounted(() => sources.load())
</script>

<template>
  <div class="min-h-0 flex-1 overflow-y-auto px-6 py-5">
    <div class="mx-auto max-w-5xl">
      <div class="mb-5 flex items-center gap-3">
        <div>
          <span class="chip bg-accent-soft text-[11px] font-semibold uppercase tracking-wider text-accent-text">
            DATA SOURCES
          </span>
          <h1 class="display-title mt-1.5 text-[22px] font-bold text-ink">信息源管理</h1>
          <p class="text-[12.5px] text-ink-3">
            当前收录 <strong class="tnum text-ink">{{ totalNotices?.toLocaleString() ?? '—' }}</strong> 条通知
          </p>
        </div>
        <div class="flex-1" />
        <button class="btn-primary" @click="editing = blank()">+ 添加信息源</button>
      </div>

      <!-- 编辑表单 -->
      <SpotlightCard
        v-if="editing"
        :interactive="false"
        class="mb-5 rounded-[24px] px-5 py-5"
      >
        <h2 class="mb-3.5 text-[14px] font-semibold text-ink">
          {{ editing.id ? '编辑信息源' : '新建信息源' }}
        </h2>

        <div class="grid gap-3 sm:grid-cols-2">
          <label class="block">
            <span class="mb-1 block text-[12px] text-ink-2">名称</span>
            <input v-model="editing.name" class="field" placeholder="深圳技术大学公文通" />
          </label>

          <label class="block">
            <span class="mb-1 block text-[12px] text-ink-2">同步间隔（分钟）</span>
            <input v-model.number="editing.sync_interval" type="number" min="10" max="1440" class="field" />
            <span class="mt-1 block text-[11px] text-ink-3">
              建议 ≥ 60 分钟。过于频繁会触发站点风控。
            </span>
          </label>

          <label class="block sm:col-span-2">
            <span class="mb-1 block text-[12px] text-ink-2">列表页地址</span>
            <input v-model="editing.url" class="field" placeholder="https://…/list.jsp?urltype=…" />
          </label>

          <label class="block">
            <span class="mb-1 block text-[12px] text-ink-2">获取方式</span>
            <select v-model="editing.fetcher" class="field">
              <option v-for="f in FETCHERS" :key="f.key" :value="f.key">{{ f.label }}</option>
            </select>
          </label>

          <label class="block">
            <span class="mb-1 block text-[12px] text-ink-2">解析规则</span>
            <select v-model="editing.parser" class="field">
              <option v-for="p in PARSERS" :key="p.key" :value="p.key">{{ p.label }}</option>
            </select>
          </label>

          <label class="block">
            <span class="mb-1 block text-[12px] text-ink-2">页间间隔（秒）</span>
            <input v-model.number="editing.page_interval" type="number" step="0.5" min="1" max="30" class="field" />
            <span class="mt-1 block text-[11px] text-ink-3">
              翻页之间的等待。默认 2.5 秒，不要再调低。
            </span>
          </label>

          <label class="block">
            <span class="mb-1 block text-[12px] text-ink-2">首次回填页数</span>
            <input
              v-model.number="editing.config.initial_backfill_pages"
              type="number"
              min="1"
              max="100"
              class="field"
            />
            <span class="mt-1 block text-[11px] text-ink-3">
              仅首次建库时生效，每页 20 条。默认 10 页 = 200 条。
            </span>
          </label>

          <label class="flex items-center gap-2 sm:col-span-2">
            <input v-model="editing.requires_login" type="checkbox" class="h-4 w-4 accent-[var(--accent)]" />
            <span class="text-[12.5px] text-ink-2">
              需要登录校园统一身份认证（深技大公文通需要勾选）
            </span>
          </label>
        </div>

        <div class="mt-4 flex gap-2">
          <button class="btn-primary" :disabled="saving" @click="save">
            {{ saving ? '保存中…' : '保存' }}
          </button>
          <button class="btn-ghost" @click="editing = null">取消</button>
        </div>
      </SpotlightCard>

      <!-- 源列表 -->
      <SpotlightCard v-if="!sources.items.length" :interactive="false" class="rounded-[24px] py-14 text-center">
        <p class="mb-1.5 text-[13px] text-ink-2">还没有信息源</p>
        <p class="mb-4 text-[12px] text-ink-3">
          可以先用深技大公文通的配置试一下：
        </p>
        <code class="block px-4 text-[11.5px] leading-relaxed text-ink-3">
          https://nbw.sztu.edu.cn/list.jsp?urltype=tree.TreeTempUrl&amp;wbtreeid=1029
        </code>
      </SpotlightCard>

      <SpotlightCard
        v-for="s in sources.items"
        :key="s.id"
        class="mb-3 rounded-[20px] px-5 py-3.5"
      >
        <div class="flex flex-wrap items-center gap-2.5">
        <span class="h-2 w-2 flex-none rounded-full" :class="healthStyle(s.health_status).dot" />
        <div class="min-w-0 flex-1">
          <div class="flex items-center gap-2">
            <span class="text-[13.5px] font-semibold text-ink">{{ s.name }}</span>
            <span v-if="!s.enabled" class="chip bg-surface-3 text-ink-3">已停用</span>
          </div>
          <div class="truncate text-[11.5px] text-ink-3" :title="s.url">{{ s.url }}</div>
        </div>
        <span class="tnum text-[11.5px] text-ink-3">每 {{ s.sync_interval }} 分钟</span>
        <button class="btn-quiet !py-1 !text-[12px]" @click="openPicker(s)">选择器</button>
        <button class="btn-quiet !py-1 !text-[12px]" @click="edit(s)">编辑</button>
        <button class="btn-quiet !py-1 !text-[12px]" @click="toggleEnabled(s)">
          {{ s.enabled ? '停用' : '启用' }}
        </button>
        <button
          class="btn-quiet !py-1 !text-[12px] hover:!text-urgent"
          @click="remove(s)"
        >
          删除
        </button>
        </div>
      </SpotlightCard>
    </div>

    <!-- 可视化选择器（全屏） -->
    <SelectorPicker
      v-if="pickerSource"
      :source="pickerSource"
      @close="pickerSource = null"
      @saved="onSelectorsSaved"
    />
  </div>
</template>
