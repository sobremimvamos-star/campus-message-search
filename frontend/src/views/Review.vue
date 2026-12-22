<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { getLabels, saveLabel } from '@/api/eval'
import { useUiStore } from '@/stores/ui'

const router = useRouter()
const ui = useUiStore()
const items = ref([])
const categories = ref([])
const stats = ref({ total: 0, labeled: 0, reviewed: 0, remaining: 0 })
const currentIndex = ref(0)
const loading = ref(true)
const saving = ref(false)
const error = ref('')
const note = ref('')

const current = computed(() => items.value[currentIndex.value] || null)
const progress = computed(() => stats.value.total ? Math.round(stats.value.labeled / stats.value.total * 100) : 0)

function syncNote() {
  note.value = current.value?.note || ''
}

function firstUnlabeled() {
  const idx = items.value.findIndex((item) => !item.gold_category)
  return idx >= 0 ? idx : 0
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await getLabels()
    items.value = data.items || []
    categories.value = data.categories || []
    stats.value = data.stats || stats.value
    currentIndex.value = firstUnlabeled()
    syncNote()
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}

function selectItem(index) {
  if (index < 0 || index >= items.value.length) return
  currentIndex.value = index
  syncNote()
}

function nextUnlabeled(from = currentIndex.value) {
  if (!items.value.length) return 0
  for (let step = 1; step <= items.value.length; step += 1) {
    const idx = (from + step) % items.value.length
    if (!items.value[idx].gold_category) return idx
  }
  return Math.min(from + 1, items.value.length - 1)
}

async function label(category) {
  if (!current.value || saving.value) return
  saving.value = true
  try {
    const data = await saveLabel(current.value.index, {
      gold_category: category,
      labeled_by: 'human',
      reviewed: true,
      note: note.value.trim(),
    })
    items.value[currentIndex.value] = data.item
    stats.value = data.stats
    ui.success(`已保存：${category}`)
    if (stats.value.remaining > 0) selectItem(nextUnlabeled(currentIndex.value))
  } catch (e) {
    ui.error(`保存失败：${e.message}`)
  } finally {
    saving.value = false
  }
}

function skip() {
  if (items.value.length) selectItem(nextUnlabeled(currentIndex.value))
}

function openNotice() {
  if (current.value?.url) window.open(current.value.url, '_blank', 'noopener,noreferrer')
}

onMounted(load)
</script>

<template>
  <div class="flex min-h-0 flex-1 flex-col overflow-y-auto px-6 py-4">
    <div class="mx-auto flex w-full max-w-6xl flex-col gap-4">
      <div class="glass-stage flex flex-wrap items-center justify-between gap-3 rounded-[22px] px-5 py-4">
        <div>
          <span class="chip bg-accent-soft text-[11px] font-semibold uppercase tracking-wider text-accent-text">
            HUMAN BENCHMARK
          </span>
          <div class="display-title mt-1 text-[20px] font-bold text-ink">人工标注评测</div>
          <p class="mt-0.5 text-[12.5px] text-ink-3">
            逐条选择通知所属类别。页面不显示系统预测，避免影响人工判断。
          </p>
        </div>
        <button class="btn-ghost" @click="router.push({ name: 'inbox' })">返回收件箱</button>
      </div>

      <div v-if="loading" class="glass-stage rounded-[22px] p-6 text-[13px] text-ink-3">正在读取候选通知…</div>
      <div v-else-if="error" class="glass-stage rounded-[22px] border-urgent bg-urgent-soft p-5 text-[13px] text-urgent">
        {{ error }}
        <button class="ml-3 underline" @click="load">重试</button>
      </div>
      <div v-else-if="!current" class="glass-stage rounded-[22px] p-6 text-[13px] text-ink-2">没有可标注的候选通知。</div>

      <div v-else class="grid min-h-0 flex-1 gap-4 lg:grid-cols-[minmax(0,1fr)_288px]">
        <section class="glass-stage glass-prism relative min-w-0 rounded-[24px] p-6">
          <div class="relative z-10">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="text-[12px] font-semibold text-accent-text">
                第 {{ currentIndex + 1 }} 条 / 共 {{ stats.total }} 条
              </div>
              <div class="text-[12px] text-ink-3">已标注 {{ stats.labeled }} · 剩余 {{ stats.remaining }}</div>
            </div>
            <div class="mt-3 h-1.5 overflow-hidden rounded-full bg-surface-3">
              <div class="h-full rounded-full bg-gradient-to-r from-accent to-[#06b6d4] transition-all" :style="{ width: `${progress}%` }" />
            </div>

        <h1 class="mt-7 text-[22px] font-semibold leading-relaxed text-ink">{{ current.title }}</h1>
        <div class="mt-4 flex flex-wrap gap-x-5 gap-y-2 text-[12.5px] text-ink-3">
          <span v-if="current.department">单位：{{ current.department }}</span>
          <span v-if="current.site_category">站点栏目：{{ current.site_category }}</span>
          <span v-if="current.publish_date">发布日期：{{ current.publish_date }}</span>
        </div>

        <div class="mt-8 rounded-lg bg-surface-2 p-4">
          <div class="text-[13px] font-semibold text-ink">选择人工类别</div>
          <div class="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3">
            <button
              v-for="category in categories"
              :key="category"
              class="rounded-lg border px-3 py-2.5 text-left text-[13px] transition"
              :class="current.gold_category === category
                ? 'border-accent bg-accent-soft font-semibold text-accent-text'
                : 'border-line-2 text-ink-2 hover:border-accent hover:bg-accent-soft'"
              :disabled="saving"
              @click="label(category)"
            >
              {{ category }}
            </button>
          </div>
          <p class="mt-3 text-[11.5px] text-ink-3">点击类别后会立即保存，并自动进入下一条未标注通知。</p>
        </div>

        <label class="mt-5 block">
          <span class="text-[12px] font-semibold text-ink-2">备注（可选）</span>
          <textarea v-model="note" class="field mt-1.5 min-h-[72px] resize-y" placeholder="例如：同时涉及竞赛和活动时，按主要目的归类" />
        </label>

        <div class="mt-5 flex flex-wrap gap-2">
          <button class="btn-ghost" :disabled="currentIndex === 0" @click="selectItem(currentIndex - 1)">← 上一条</button>
          <button class="btn-ghost" @click="skip">跳过</button>
          <button v-if="current.url" class="btn-ghost" @click="openNotice">打开原通知 ↗</button>
        </div>
          </div>
        </section>

        <aside class="glass-stage rounded-[24px] p-4">
        <div class="text-[13px] font-semibold text-ink">候选列表</div>
        <div class="mt-3 max-h-[calc(100vh-250px)] space-y-1 overflow-y-auto pr-1">
          <button
            v-for="(item, index) in items"
            :key="item.id || index"
            class="w-full rounded-lg border px-2.5 py-2 text-left transition"
            :class="index === currentIndex ? 'border-accent bg-accent-soft' : 'border-transparent hover:bg-surface-2'"
            @click="selectItem(index)"
          >
            <div class="flex items-center gap-2 text-[11px] text-ink-3">
              <span class="tnum">{{ index + 1 }}</span>
              <span v-if="item.gold_category" class="rounded bg-ok-soft px-1.5 py-0.5 text-ok">已标</span>
              <span v-else class="rounded bg-surface-3 px-1.5 py-0.5 text-ink-3">待标</span>
            </div>
            <div class="mt-1 line-clamp-2 text-[12px] leading-snug text-ink-2">{{ item.title }}</div>
          </button>
        </div>
      </aside>
      </div>
    </div>
  </div>
</template>
