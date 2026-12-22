<script setup>
/**
 * 手动粘贴导入 —— 保底通道。
 *
 * 为什么必须有（见 DESIGN.md 7.1.1）：
 *   aTrust 认证可能失效、WAF 可能拦截、学校可能改版。
 *   无论哪种情况，**用户手动粘贴的内容都必须能进入系统**。
 *   这是「信息不遗漏」定位的最后防线。
 *
 * 支持三种输入，后端自动识别：
 *   1. 整页 HTML 源码  → 走 BodaCMSParser（与自动抓取完全同一套规则）
 *   2. 列表区域复制的文本（标题 + 日期多行）→ 启发式列表解析
 *   3. 单条通知的正文段落 → 作为一条通知，标题取首行
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import SpotlightCard from '@/components/SpotlightCard.vue'
import client from '@/api/client'
import { useSourcesStore } from '@/stores/sources'
import { useSystemStore } from '@/stores/system'
import { useUiStore } from '@/stores/ui'

const router = useRouter()
const sources = useSourcesStore()
const system = useSystemStore()
const ui = useUiStore()

const rawText = ref('')
const sourceId = ref(null)
const importing = ref(false)
const result = ref(null)

const enabledSources = computed(() => sources.items.filter((s) => s.enabled))

/** 粗略猜一下用户贴的是什么，给他即时反馈（最终判定在后端）。 */
const guess = computed(() => {
  const t = rawText.value.trim()
  if (!t) return null
  if (/<li[^>]*class=["'][^"']*clearfix/i.test(t) || /<html/i.test(t)) {
    return { kind: 'html', label: '看起来是整页 HTML 源码，将用与自动抓取相同的规则解析' }
  }
  const lines = t.split('\n').filter((l) => l.trim())
  if (lines.length >= 3 && /\d{4}-\d{2}-\d{2}/.test(t)) {
    return { kind: 'list', label: '看起来是列表文本（多行 + 日期），将按列表解析' }
  }
  return { kind: 'single', label: '看起来是单条内容，将作为一条通知导入（标题取首行）' }
})

async function doImport() {
  const text = rawText.value.trim()
  if (!text) {
    ui.warn('请先粘贴内容')
    return
  }

  importing.value = true
  result.value = null
  try {
    result.value = await client.post('/notices/import', {
      raw_text: text,
      source_id: sourceId.value || null,
    })
    if (result.value.imported > 0) {
      ui.success(
        `已导入 ${result.value.imported} 条` +
          (result.value.skipped ? `，跳过重复 ${result.value.skipped} 条` : '')
      )
      rawText.value = ''
      system.refresh()
    } else {
      ui.info('没有新增内容（可能都已存在）')
    }
  } catch (e) {
    ui.error(`导入失败：${e.message}`)
  } finally {
    importing.value = false
  }
}

onMounted(() => sources.load())
</script>

<template>
  <div class="min-h-0 flex-1 overflow-y-auto px-6 py-5">
    <div class="mx-auto max-w-4xl">
      <div class="mb-5">
        <span class="chip bg-accent-soft text-[11px] font-semibold uppercase tracking-wider text-accent-text">
          MANUAL IMPORT
        </span>
        <h1 class="display-title mt-1.5 text-[22px] font-bold text-ink">手动粘贴导入</h1>
        <p class="mt-1 text-[12.5px] leading-relaxed text-ink-3">
          当自动抓取不可用时（登录失效、被安全策略拦截、学校改版），
          你可以把公文通页面上的内容直接复制粘贴到这里。导入的通知会走
          <strong class="font-semibold text-ink-2">完全相同</strong>的解析、去重与 AI 分析流程。
        </p>
      </div>

      <!-- 支持的格式 -->
      <SpotlightCard :interactive="false" class="mb-4 rounded-[22px] px-5 py-4">
        <div class="mb-2 text-[12.5px] font-semibold text-ink">支持三种粘贴内容</div>
        <ol class="space-y-1 text-[12px] leading-relaxed text-ink-2">
          <li><strong class="font-semibold">整页源码</strong> —— 在通知列表页按 Ctrl+U，全选复制。解析最准确。</li>
          <li><strong class="font-semibold">列表文本</strong> —— 直接框选列表区域复制，含标题与日期。</li>
          <li><strong class="font-semibold">单条正文</strong> —— 打开某条通知，复制正文，作为一条通知导入。</li>
        </ol>
        <p class="mt-2 text-[11.5px] text-ink-3">
          程序会自动识别你贴的是哪一种，不需要手动选择。
        </p>
      </SpotlightCard>

      <!-- 输入 -->
      <SpotlightCard prism :interactive="false" class="rounded-[24px] px-5 py-5">
        <div class="mb-2.5 flex flex-wrap items-center gap-2.5">
          <span class="text-[12.5px] text-ink-2">归入信息源</span>
          <select v-model="sourceId" class="rounded-xl border border-line bg-surface-2 px-3 py-1.5 text-[12.5px] outline-none focus:border-accent">
            <option :value="null">自动（默认信息源）</option>
            <option v-for="s in enabledSources" :key="s.id" :value="s.id">{{ s.name }}</option>
          </select>
        </div>

        <textarea
          v-model="rawText"
          rows="12"
          class="field resize-y font-mono !text-[12px] leading-relaxed"
          placeholder="在这里粘贴通知内容（HTML 源码 / 列表文本 / 正文段落）…"
        />

        <div class="mt-3 flex flex-wrap items-center gap-3">
          <button class="btn-primary" :disabled="importing || !rawText.trim()" @click="doImport">
            {{ importing ? '导入中…' : '导入' }}
          </button>
          <button v-if="rawText" class="btn-ghost" @click="rawText = ''">清空</button>
          <span v-if="guess" class="text-[11.5px] text-ink-3">{{ guess.label }}</span>
        </div>
      </SpotlightCard>

      <!-- 结果 -->
      <SpotlightCard v-if="result" :interactive="false" class="mt-4 rounded-[24px] px-5 py-5">
        <div class="mb-3 flex flex-wrap items-center gap-4">
          <span class="text-[13px] font-semibold text-ink">
            导入结果
          </span>
          <span class="chip bg-ok-soft text-ok">新增 {{ result.imported }}</span>
          <span v-if="result.skipped" class="chip bg-surface-3 text-ink-3">
            重复 {{ result.skipped }}
          </span>
          <span v-if="result.detected_format" class="chip bg-accent-soft text-accent-text">
            识别为 {{ result.detected_format }}
          </span>
        </div>

        <div
          v-for="(d, i) in result.detail || []"
          :key="i"
          class="flex items-start gap-2.5 border-b border-line py-1.5 text-[12px] last:border-0"
        >
          <span
            class="chip flex-none"
            :class="d.status === 'imported' ? 'bg-ok-soft text-ok' : 'bg-surface-3 text-ink-3'"
          >
            {{ d.status === 'imported' ? '已导入' : '已存在' }}
          </span>
          <span class="min-w-0 flex-1 text-ink-2">{{ d.title }}</span>
        </div>

        <button
          v-if="result.imported > 0"
          class="btn-ghost mt-3"
          @click="router.push({ name: 'inbox' })"
        >
          去收件箱查看 →
        </button>
      </SpotlightCard>
    </div>
  </div>
</template>
