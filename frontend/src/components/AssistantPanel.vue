<script setup>
/**
 * 小通的对话面板。
 *
 * 从公仔上方展开（不是居中弹窗）—— 保持"公仔就在那儿"的空间关系，
 * 用户不会失去方位感。
 */
import { computed, nextTick, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import Mascot from './Mascot.vue'
import { useAssistantStore } from '@/stores/assistant'

const router = useRouter()
const assistant = useAssistantStore()

const draft = ref('')
const scrollBox = ref(null)

const SUGGESTIONS = [
  '这周有什么要交的',
  '奖学金有哪些',
  '把第 1 条加入明天日历',
  '一共多少条',
]

/** 有紧急截止时，第一条建议换成"这周要交什么"。 */
const suggestions = computed(() => SUGGESTIONS)

const canSend = computed(() => draft.value.trim() && !assistant.busy)

async function submit(text) {
  const content = (text ?? draft.value).trim()
  if (!content || assistant.busy) return
  draft.value = ''
  await assistant.send(content)
}

/** 新消息进来时滚到底部。 */
watch(
  () => [assistant.messages.length, assistant.busy],
  async () => {
    await nextTick()
    const el = scrollBox.value
    if (el) el.scrollTop = el.scrollHeight
  }
)

/**
 * 从详情抽屉点「问小通」时，store 会设一个预填内容。
 * 这里把它搬进输入框并聚焦 —— 不自动发送，用户可能想换个问法。
 */
watch(
  () => assistant.prefill,
  async (v) => {
    if (!v) return
    draft.value = v
    assistant.prefill = ''
    await nextTick()
    inputBox.value?.focus()
  }
)

const inputBox = ref(null)

// ---------------------------------------------------------------------
// 极简 Markdown
// ---------------------------------------------------------------------
// 不引第三方库（为了几十 KB 装一个 markdown 解析器不值得），
// 只支持助手实际会用的三种：**加粗**、`代码`、列表与换行。
//
// ⚠️ 必须先转义 HTML 再做替换 —— 助手输出里可能带用户的通知标题，
//    而通知标题来自外部网页。顺序反了就是 XSS。
function escapeHtml(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function renderMarkdown(text) {
  let html = escapeHtml(text)
  html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
  html = html.replace(/`([^`]+)`/g, '<code class="rounded bg-surface-3 px-1 py-px text-[12px]">$1</code>')
  // 以 - 或 * 开头的行 → 列表项
  html = html.replace(/^[-*]\s+(.+)$/gm, '<span class="flex gap-1.5"><span class="text-ink-3">•</span><span>$1</span></span>')
  // 斜体（助手用它标注"降级"之类的说明）
  html = html.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, '$1<em class="text-ink-3">$2</em>')
  return html.replace(/\n/g, '<br />')
}
</script>

<template>
  <!-- 面板 -->
  <transition
    enter-active-class="transition duration-200 ease-out"
    enter-from-class="translate-y-3 opacity-0"
    leave-active-class="transition duration-150 ease-in"
    leave-to-class="translate-y-2 opacity-0"
  >
    <section
      v-if="assistant.open"
      class="glass-stage fixed bottom-[92px] right-5 z-[240] flex h-[min(560px,72vh)] w-[min(392px,92vw)]
             flex-col overflow-hidden rounded-[26px] shadow-drawer"
    >
      <!-- 头部 -->
      <header class="flex flex-none items-center gap-2.5 border-b border-line px-3.5 py-3">
        <div class="h-7 w-7 flex-none">
          <Mascot :state="assistant.mascotState" />
        </div>
        <div class="min-w-0 flex-1">
          <div class="text-[13px] font-semibold text-ink">小通</div>
          <div class="truncate text-[11px] text-ink-3">
            {{ assistant.configured ? '已接入大模型' : '未配置大模型 · 结构化提问可用' }}
          </div>
        </div>
        <button
          v-if="!assistant.configured"
          class="chip cursor-pointer bg-accent-soft !px-2 !py-0.5 text-[11px] font-medium text-accent-text transition hover:brightness-95"
          title="前往配置大模型 API Key"
          @click="assistant.hide(); router.push({ name: 'settings' })"
        >
          去配置 →
        </button>
        <button
          class="btn-quiet !px-1.5 !py-1 !text-[12px]"
          title="清空对话"
          @click="assistant.clear()"
        >
          ↺
        </button>
        <button
          class="btn-quiet !px-1.5 !py-1 !text-[14px] leading-none"
          title="收起"
          @click="assistant.hide()"
        >
          ✕
        </button>
      </header>

      <!-- 消息区 -->
      <div ref="scrollBox" class="min-h-0 flex-1 space-y-3 overflow-y-auto px-3.5 py-3.5">
        <div
          v-for="(m, i) in assistant.messages"
          :key="i"
          class="flex"
          :class="m.role === 'user' ? 'justify-end' : 'justify-start'"
        >
          <div
            class="max-w-[86%] rounded-xl px-3 py-2 text-[12.5px] leading-relaxed"
            :class="
              m.role === 'user'
                ? 'bg-gradient-to-br from-accent to-[#3b82f6] text-white shadow-sm'
                : m.error
                  ? 'bg-urgent-soft text-urgent'
                  : 'bg-surface-2 text-ink-2'
            "
          >
            <div v-if="m.role === 'user'" class="whitespace-pre-wrap">{{ m.content }}</div>
            <div v-else v-html="renderMarkdown(m.content)" />

            <!-- 引用编号：点了直接打开那条通知 -->
            <div v-if="m.citations?.length" class="mt-2 flex flex-wrap gap-1.5">
              <button
                v-for="id in m.citations"
                :key="id"
                class="tnum rounded-md border border-line bg-surface px-1.5 py-0.5
                       text-[11px] text-ink-3 transition hover:border-accent hover:text-accent"
                :title="`打开通知 #${id}`"
                @click="assistant.openCitation(id)"
              >
                #{{ id }}
              </button>
            </div>
          </div>
        </div>

        <!-- 正在思考 -->
        <div v-if="assistant.busy" class="flex justify-start">
          <div class="flex items-center gap-2 rounded-xl bg-surface-2 px-3 py-2">
            <span class="skeleton h-2 w-2 rounded-full" />
            <span class="skeleton h-2 w-2 rounded-full" style="animation-delay: .15s" />
            <span class="skeleton h-2 w-2 rounded-full" style="animation-delay: .3s" />
          </div>
        </div>

        <!-- 待确认的写操作 -->
        <div
          v-if="assistant.pendingAction"
          class="rounded-xl border border-soon bg-soon-soft px-3 py-2.5"
        >
          <div class="mb-1.5 text-[11.5px] font-semibold text-soon">
            需要你确认
          </div>
          <p class="mb-2 text-[12.5px] leading-relaxed text-ink-2">
            {{ assistant.pendingAction.summary }}
          </p>
          <ul
            v-if="assistant.pendingAction.titles?.length"
            class="mb-2.5 space-y-0.5 text-[11.5px] text-ink-3"
          >
            <li v-for="(t, i) in assistant.pendingAction.titles" :key="i" class="truncate">
              · {{ t }}
            </li>
          </ul>
          <div class="flex gap-2">
            <button class="btn-primary !py-1 !text-[12px]" @click="assistant.confirmAction()">
              确定
            </button>
            <button class="btn-ghost !py-1 !text-[12px]" @click="assistant.cancelAction()">
              取消
            </button>
          </div>
        </div>
      </div>

      <!-- 快捷提问 -->
      <div
        v-if="assistant.messages.length <= 2"
        class="flex flex-none flex-wrap gap-1.5 px-3.5 pb-2"
      >
        <button
          v-for="s in suggestions"
          :key="s"
          class="rounded-full border border-line px-2.5 py-1 text-[11.5px] text-ink-2
                 transition hover:border-accent hover:text-accent"
          @click="submit(s)"
        >
          {{ s }}
        </button>
      </div>

      <!-- 输入 -->
      <div class="flex flex-none items-end gap-2 border-t border-line px-3 py-2.5">
        <textarea
          ref="inputBox"
          v-model="draft"
          rows="1"
          class="max-h-[92px] min-h-[34px] flex-1 resize-none rounded-lg border border-line
                 bg-surface-2 px-2.5 py-2 text-[12.5px] leading-snug outline-none
                 transition placeholder:text-ink-3 focus:border-accent"
          placeholder="问点什么…（Enter 发送）"
          @keydown.enter.exact.prevent="submit()"
        />
        <button
          class="btn-primary !px-3 !py-2"
          :disabled="!canSend"
          @click="submit()"
        >
          ▸
        </button>
      </div>
    </section>
  </transition>
</template>
