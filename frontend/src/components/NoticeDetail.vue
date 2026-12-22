<script setup>
/**
 * 详情抽屉（右侧滑出，240ms）。
 *
 * 为什么用抽屉而不是跳页：用户是在"扫一屏、判断哪条跟我有关"，
 * 跳页会丢掉列表的滚动位置和上下文。抽屉关掉就回到原位。
 *
 * ⚠️ 正文用 content_text 渲染，不用 content_html。
 *    抓来的 HTML 是不可信内容，v-html 会引入 XSS 风险。
 *    纯文本 + 段落切分足够表达公文排版，也更安全。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import CategoryTag from './CategoryTag.vue'
import CountdownBadge from './CountdownBadge.vue'
import * as aiApi from '@/api/ai'
import * as sysApi from '@/api/system'
import { getNotice } from '@/api/notices'
import { useNoticesStore } from '@/stores/notices'
import { useAssistantStore } from '@/stores/assistant'
import { localDateStr, useCalendarStore } from '@/stores/calendar'
import { useUiStore } from '@/stores/ui'
import { formatDateTime, relativeDate } from '@/utils/datetime'
import { aiDisplayState, noticeCategory } from '@/utils/notice'

const notices = useNoticesStore()
const assistant = useAssistantStore()
const calendar = useCalendarStore()
const ui = useUiStore()
const addedCal = ref(false)

const categories = ref([])
const attachments = ref([])
const fixing = ref(false)
const fetchingContent = ref(false)
const showPicker = ref(false)

const notice = computed(() => notices.detail || notices.current)
const open = computed(() => notices.drawerOpen)

const paragraphs = computed(() => {
  const text = notices.detail?.content_text
  if (!text) return []
  return text
    .split(/\n+/)
    .map((p) => p.trim())
    .filter(Boolean)
})

const category = computed(() => noticeCategory(notice.value))

const aiState = computed(() => aiDisplayState(notice.value))

const isStarred = computed(() => notice.value?.user_status === 'starred')
const isUnread = computed(() => notice.value?.user_status === 'unread')

const originalUrl = computed(() => notice.value?.url || '')

// ---------------------------------------------------------------------
// 分类修正
// ---------------------------------------------------------------------
async function loadCategories() {
  if (categories.value.length) return
  try {
    const res = await aiApi.getCategories()
    categories.value = res.categories || []
  } catch {
    /* 拿不到就只展示不可改，不影响阅读 */
  }
}

async function fixCategory(cat) {
  showPicker.value = false
  if (!notice.value || cat === notice.value.ai_category) return
  fixing.value = true
  try {
    const res = await aiApi.fixCategory(notice.value.id, cat)
    notices.applyCategoryFix(notice.value.id, cat)
    // 后端会顺带学到偏好规则（返回新建/更新的规则 id 列表）。
    // 把"学到了什么"告诉用户，否则"我改了一条，怎么整个部门都变了"会成为困惑。
    const learned = res.learned_rules?.length || 0
    if (learned > 1) {
      ui.success(`已改为「${cat}」，并记住：该单位与这类标题默认归为此类`)
    } else if (learned === 1) {
      ui.success(`已改为「${cat}」，并记住这类标题`)
    } else {
      ui.success(`已改为「${cat}」`)
    }
  } catch (e) {
    ui.error(`修正失败：${e.message}`)
  } finally {
    fixing.value = false
  }
}

// ---------------------------------------------------------------------
// 正文
// ---------------------------------------------------------------------
async function fetchContent() {
  if (!notice.value) return
  fetchingContent.value = true
  try {
    const res = await sysApi.fetchOneContent(notice.value.id)
    if (res.success) {
      ui.success(`已抓取正文 ${res.chars} 字`)
      // 重新拉一次详情，拿到完整正文（抓取接口只返回字数）
      notices.detail = await getNotice(notice.value.id)
      notices.applyContentFetched(notice.value.id, notices.detail.content_text)
    } else {
      ui.warn(res.message || '抓取失败')
    }
  } catch (e) {
    ui.error(`抓取失败：${e.message}`)
  } finally {
    fetchingContent.value = false
  }
}

async function loadAttachments() {
  attachments.value = []
  if (!notice.value) return
  try {
    const res = await sysApi.getAttachments(notice.value.id)
    attachments.value = res.attachments || []
  } catch {
    /* 附件列表拿不到不影响正文阅读 */
  }
}

// ---------------------------------------------------------------------
// 状态操作
// ---------------------------------------------------------------------
function toggleStar() {
  notices.toggleStar(notice.value.id)
}

function markUnread() {
  notices.setStatus(notice.value.id, 'unread')
  ui.info('已标为未读')
}

async function addDetailToCalendar() {
  if (!notice.value) return
  const targetDate = notice.value.ai_deadline || localDateStr()
  try {
    await calendar.createTask({
      title: notice.value.title,
      task_date: targetDate,
      category: category.value || '公文通',
      description: notice.value.ai_summary || '',
      source_type: 'notice',
      notice_id: notice.value.id,
    })
    addedCal.value = true
    ui.success(`已加入 ${targetDate} 的日历`)
  } catch (e) {
    ui.error(`添加失败：${e.message}`)
  }
}

function close() {
  notices.close()
}

function onKey(e) {
  if (e.key === 'Escape' && open.value) close()
}

watch(
  () => notices.detail?.id,
  (id) => {
    addedCal.value = false
    if (id) {
      loadCategories()
      loadAttachments()
    }
  }
)

onMounted(() => document.addEventListener('keydown', onKey))
onBeforeUnmount(() => document.removeEventListener('keydown', onKey))
</script>

<template>
  <!-- 遮罩 -->
  <div
    class="fixed inset-0 z-[200] bg-black/45 backdrop-blur-[2px] transition-opacity duration-200"
    :class="open ? 'opacity-100' : 'pointer-events-none opacity-0'"
    @click="close"
  />

  <!-- 抽屉：磨砂星空玻璃 -->
  <aside
    class="glass-stage fixed inset-y-0 right-0 z-[201] flex w-[min(620px,92vw)] flex-col
           border-l border-line-2 shadow-drawer transition-transform
           duration-drawer ease-drawer"
    :class="open ? 'translate-x-0' : 'translate-x-full'"
    :aria-hidden="!open"
  >
    <!-- 头部 -->
    <div class="flex items-start gap-3 border-b border-line px-[22px] py-[18px]">
      <!--
        标题限 3 行：公文标题经常很长（"关于对'十五五'国家重点研发计划…"），
        不限的话一个标题就能占掉半个抽屉，正文几乎看不见。
        完整标题放在 title 属性里，悬停可见。
      -->
      <h2
        class="line-clamp-3 flex-1 text-[17px] font-bold leading-[1.45] text-ink"
        :title="notice?.title"
      >
        {{ notice?.title || '加载中…' }}
      </h2>
      <button
        class="rounded-md px-1.5 py-0.5 text-[20px] leading-none text-ink-3
               hover:bg-surface-3 hover:text-ink"
        title="关闭（Esc）"
        @click="close"
      >
        ✕
      </button>
    </div>

    <!-- 正文区 -->
    <div class="flex-1 overflow-y-auto px-[22px] pb-10 pt-5">
      <template v-if="notice">
        <!-- 元信息 -->
        <div
          class="mb-[18px] flex flex-wrap items-center gap-x-3 gap-y-1.5 border-b
                 border-line pb-3.5 text-[12.5px] text-ink-3"
        >
          <div class="relative">
            <CategoryTag
              :category="category"
              :clickable="true"
              title="点击修正分类"
              @click="showPicker = !showPicker"
            />
            <div v-if="showPicker" class="fixed inset-0 z-10" @click="showPicker = false" />
            <div
              v-if="showPicker"
              class="glass-stage absolute left-0 z-20 mt-1.5 w-[168px] rounded-xl
                     p-1.5 shadow-drawer"
            >
              <div class="px-2 pb-1 text-[11px] text-ink-3">
                {{ fixing ? '正在保存…' : '修正为' }}
              </div>
              <button
                v-for="c in categories"
                :key="c"
                class="flex w-full items-center gap-2 rounded-md px-2 py-1 text-left
                       text-[12.5px] hover:bg-surface-3"
                :class="c === notice.ai_category && 'font-semibold text-accent-text'"
                @click="fixCategory(c)"
              >
                {{ c }}
              </button>
            </div>
          </div>

          <span v-if="notice.department">{{ notice.department }}</span>
          <span v-if="notice.publish_date" class="tnum">{{ notice.publish_date }}</span>
          <span v-if="notice.has_attachment">📎 有附件</span>
          <CountdownBadge :deadline="notice.ai_deadline" />
        </div>

        <!-- AI 分析结果 -->
        <div
          v-if="aiState !== 'pending' || !notices.detail"
          class="mb-5 max-w-[640px] rounded-2xl border-l-[3.5px] border-accent
                 bg-accent-soft px-[16px] py-[14px]"
        >
          <div
            class="mb-1.5 text-[11px] font-bold uppercase tracking-[0.5px] text-accent-text"
          >
            AI 摘要
          </div>

          <p v-if="aiState === 'summary'" class="text-[13px] leading-relaxed text-ink">
            {{ notice.ai_summary }}
          </p>

          <!-- 摘要是标题的复述：说明原因并给出下一步，而不是重复标题 -->
          <p
            v-else-if="aiState === 'title_only'"
            class="text-[13px] leading-relaxed text-ink-2"
          >
            这条通知还没有正文，目前只能给出分类和截止时间。
            抓取正文后可以生成真正的摘要。
          </p>

          <p v-else-if="aiState === 'failed'" class="text-[13px] text-ink-2">
            这条通知的分析失败了，可以稍后重试。
          </p>

          <p v-else class="text-[13px] text-ink-3">
            <span class="skeleton inline-block h-[13px] w-2/3 align-middle" />
          </p>

          <div
            v-if="notice.ai_target_audience || notice.ai_importance"
            class="mt-2.5 flex flex-wrap gap-x-4 gap-y-1 text-[11.5px] text-ink-3"
          >
            <span v-if="notice.ai_target_audience">
              面向：{{ notice.ai_target_audience }}
            </span>
            <span v-if="notice.ai_importance">
              重要度：{{ '★'.repeat(notice.ai_importance) }}
            </span>
          </div>
        </div>

        <!-- 附件（只给链接，不下载本体） -->
        <div v-if="attachments.length" class="mb-5 max-w-[640px]">
          <div class="mb-1.5 text-[11px] font-bold uppercase tracking-[0.5px] text-ink-3">
            附件
          </div>
          <a
            v-for="(a, i) in attachments"
            :key="i"
            :href="a.url"
            target="_blank"
            rel="noreferrer"
            class="mb-1 flex items-center gap-2 rounded-md border border-line
                   bg-surface-2 px-2.5 py-1.5 text-[12.5px] text-ink-2
                   hover:border-line-2 hover:text-accent"
          >
            📎 <span class="truncate">{{ a.name || '附件' }}</span>
          </a>
          <p class="mt-1 text-[11px] text-ink-3">
            附件由学校站点提供，点击将在浏览器中打开
          </p>
        </div>

        <!-- 正文 -->
        <div v-if="notices.detailLoading" class="max-w-[640px] space-y-2.5">
          <span class="skeleton block h-3.5 w-full" />
          <span class="skeleton block h-3.5 w-[92%]" />
          <span class="skeleton block h-3.5 w-[78%]" />
        </div>

        <div
          v-else-if="paragraphs.length"
          class="max-w-[640px] text-[14px] leading-[1.85] text-ink-2"
        >
          <p v-for="(p, i) in paragraphs" :key="i" class="mb-[13px]">{{ p }}</p>
        </div>

        <div
          v-else-if="originalUrl"
          class="max-w-[640px] rounded-lg border border-dashed border-line px-4 py-6
                 text-center"
        >
          <p class="mb-3 text-[12.5px] text-ink-3">
            这条通知还没有抓取正文。正文里通常包含报名方式、提交材料等关键信息。
          </p>
          <button class="btn-ghost" :disabled="fetchingContent" @click="fetchContent">
            {{ fetchingContent ? '抓取中…' : '抓取正文' }}
          </button>
        </div>

        <!-- 没有原文链接 = 手动粘贴进来的，抓不到，只能再粘一次 -->
        <div
          v-else
          class="max-w-[640px] rounded-lg border border-dashed border-line px-4 py-6
                 text-center"
        >
          <p class="text-[12.5px] leading-relaxed text-ink-3">
            这条通知是通过「手动粘贴导入」加入的，没有原文链接，无法自动抓取正文。<br />
            如果需要完整内容，可以在
            <button
              class="text-accent hover:underline"
              @click="$router.push({ name: 'import' })"
            >
              手动粘贴导入
            </button>
            里把正文单独粘一次。
          </p>
        </div>

        <!-- 原文链接 -->
        <p v-if="originalUrl" class="mt-6 text-[12px] text-ink-3">
          原文链接：
          <a
            :href="originalUrl"
            target="_blank"
            rel="noreferrer"
            class="break-all text-accent hover:underline"
          >
            {{ originalUrl }}
          </a>
        </p>

        <!-- 元数据（透明化：用了哪个模型、哪个版本的提示词） -->
        <p
          v-if="notice.ai_model || notice.ai_prompt_version"
          class="mt-2 text-[11px] text-ink-3"
        >
          分析模型：{{ notice.ai_model || '规则引擎' }} · 提示词
          {{ notice.ai_prompt_version || '—' }}
          <span v-if="notice.created_at">
            · 收录于 {{ formatDateTime(notice.created_at) }}
          </span>
        </p>
      </template>

      <div v-else class="space-y-3">
        <span class="skeleton block h-4 w-3/4" />
        <span class="skeleton block h-3 w-1/3" />
        <span class="skeleton block h-3.5 w-full" />
        <span class="skeleton block h-3.5 w-[90%]" />
      </div>
    </div>

    <!-- 底部操作条 -->
    <div
      v-if="notice"
      class="flex flex-none items-center gap-2 border-t border-line px-[22px] py-3"
    >
      <button
        class="btn-ghost !py-1.5 !text-[12.5px]"
        :class="isStarred && '!border-cat-amber !text-cat-amber'"
        @click="toggleStar"
      >
        {{ isStarred ? '★ 已收藏' : '☆ 收藏' }}
      </button>
      <button
        v-if="!isUnread"
        class="btn-ghost !py-1.5 !text-[12.5px]"
        @click="markUnread"
      >
        标为未读
      </button>
      <!-- 带着这条通知去问小通 —— 它就知道「这条」指的是哪一条 -->
      <button
        class="btn-ghost !py-1.5 !text-[12.5px]"
        title="针对这条通知提问"
        @click="assistant.askAbout(notice)"
      >
        🤖 问小通
      </button>
      <button
        class="btn-ghost !py-1.5 !text-[12.5px]"
        :class="addedCal && '!border-accent !text-accent-text'"
        title="写入日历日程与到期提醒"
        @click="addDetailToCalendar"
      >
        {{ addedCal ? '✓ 已入日历' : '+ 日历' }}
      </button>
      <div class="flex-1" />
      <span class="text-[11.5px] text-ink-3">
        {{ notice.publish_date ? relativeDate(notice.publish_date) : '' }}
      </span>
    </div>
  </aside>
</template>
