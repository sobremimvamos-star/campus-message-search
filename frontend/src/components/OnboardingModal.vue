<script setup>
/**
 * 首次启动使用引导（4 步紧凑版）。
 *
 * 触发规则：
 *   · 首次打开（settings.onboarding_done !== '1'）自动弹出
 *   · 完成或跳过后写入后端 settings 表，后续启动不再打扰
 *   · 随时可通过顶栏「工具箱 → 新手使用引导」再次打开
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useSettingsStore } from '@/stores/settings'

const props = defineProps({
  open: { type: Boolean, default: false },
})
const emit = defineEmits(['close', 'goto-settings'])

const settings = useSettingsStore()
const step = ref(0)

const dataDir = computed(() => settings.values.data_dir || 'D:\\campus-notice')
const wechatStateDir = computed(() => settings.values.wechat_state_dir || `${dataDir.value}\\wechat`)

const steps = computed(() => [
  {
    badge: '第 1 / 4 步 · 快速了解',
    title: '欢迎使用 Campus Studio v0.3.0',
    desc: '这是一个本地隐私优先的校园通知与日程中枢，帮你把散落在公文通、微信群、QQ 截图与 PDF 里的截止日期收成一条清晰时间线。',
    points: [
      {
        label: '数据存放位置（默认不占 C 盘）',
        detail: `${dataDir.value}（微信密钥与快照保存在 ${wechatStateDir.value}）`,
        tone: 'text-ok',
      },
      {
        label: '先试试示例数据',
        detail: '首次打开空白库已自动预置 4 条虚构【示例】通知，直接搜「开放日」或看日历即可体验。',
        tone: 'text-accent',
      },
      {
        label: '本地隐私承诺',
        detail: '所有通知、截图、微信密钥均只留在本机，不随包分发、不上传任何第三方服务器。',
        tone: 'text-ink',
      },
    ],
  },
  {
    badge: '第 2 / 4 步 · 三大收集入口',
    title: '把分散的通知一站收齐',
    desc: '不需要只靠某一个渠道，三个入口可以按需要组合使用：',
    points: [
      {
        label: '智能收件箱（公文通）',
        detail: '登录一次校园统一身份认证后自动后台同步；若缺少 Chromium 组件，也可在「工具箱 → 手动粘贴导入」录入。',
        tone: 'text-accent',
      },
      {
        label: '信息截取池（跨应用 OCR）',
        detail: '按 Ctrl+Alt+C 开启监听后用 Win+Shift+S 截取 QQ/网页/PDF 画面，离线 RapidOCR 自动识图；误截按 Ctrl+Alt+X 撤回。',
        tone: 'text-ink',
      },
      {
        label: '微信群直连（可选）',
        detail: '只读解析本机微信库，自动过滤「收到/+1/闲聊」并把明确截止日提纯出来。',
        tone: 'text-cat-green',
      },
    ],
  },
  {
    badge: '第 3 / 4 步 · 微信接入',
    title: '首次启用「拉取微信」只需 3 步',
    desc: '如果你希望从微信群一键提取待办，请保持电脑版微信登录运行：',
    points: [
      {
        label: '① 打开设置并开启开关',
        detail: '点右上「工具箱 → 偏好与大模型设置 → 微信消息（可选）」，把「启用微信消息」切到「开」。',
        tone: 'text-ink',
      },
      {
        label: '② 初始化提取密钥（可选建快照）',
        detail: '点击「初始化（提取密钥）」等待绿标「已就绪」。如担心微信写库冲突可点「建立快照（更稳）」，新发消息后记得刷新快照或切回真库。',
        tone: 'text-accent',
      },
      {
        label: '③ 截取池一键提取',
        detail: '切到顶栏「信息截取池」，选一个群聊（建议先用测试群），勾选「仅提通知/截止事」「有截止日直达日历」，点「一键提取同步」。',
        tone: 'text-cat-green',
      },
    ],
  },
  {
    badge: '第 4 / 4 步 · 日历与 AI 护栏',
    title: '防遗漏闭环与防幻觉保护',
    desc: '收下来的信息最终都会落到能执行的日程上：',
    points: [
      {
        label: '日历日程 + 提醒',
        detail: '截止任务自动上日历，支持拖拽改期、导出 .ics 日历文件，以及系统托盘 10 分钟前提醒（关闭窗口会最小化到托盘）。',
        tone: 'text-ok',
      },
      {
        label: '「小通」AI 助手写前确认',
        detail: '右下角可自然语言查通知或安排任务；任何写入日历/任务的操作都会先弹确认卡片，杜绝 AI 误改。',
        tone: 'text-accent',
      },
      {
        label: '没填 API Key 也能用',
        detail: '填写 DeepSeek 等 Key 可开启智能提纯；不填或断网时自动降级到离线规则基线，功能照常可用。',
        tone: 'text-ink',
      },
    ],
  },
])

const current = computed(() => steps.value[step.value] || steps.value[0])
const isLast = computed(() => step.value >= steps.value.length - 1)

watch(
  () => props.open,
  (val) => {
    if (val) step.value = 0
  }
)

function prev() {
  if (step.value > 0) step.value -= 1
}

function next() {
  if (!isLast.value) {
    step.value += 1
  } else {
    emit('close')
  }
}

function onKeydown(e) {
  if (!props.open) return
  if (e.key === 'Escape') {
    e.preventDefault()
    emit('close')
  } else if (e.key === 'ArrowRight') {
    e.preventDefault()
    next()
  } else if (e.key === 'ArrowLeft') {
    e.preventDefault()
    prev()
  }
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <transition name="guide">
    <div
      v-if="open"
      class="fixed inset-0 z-50 flex items-center justify-center bg-black/50 px-4 py-6 backdrop-blur-[4px]"
      role="dialog"
      aria-modal="true"
      aria-label="首次使用引导"
      @click.self="emit('close')"
    >
      <div class="studio-card flex w-full max-w-[600px] flex-col overflow-hidden rounded-[22px] shadow-drawer">
        <!-- 顶部标题栏 -->
        <div class="flex items-start justify-between gap-4 border-b border-line px-6 pt-5 pb-4">
          <div class="min-w-0">
            <span class="chip mb-2 bg-accent-soft text-[11px] font-semibold text-accent-text">
              {{ current.badge }}
            </span>
            <h2 class="text-[19px] font-semibold tracking-tight text-ink">
              {{ current.title }}
            </h2>
            <p class="mt-1.5 text-[12.5px] leading-relaxed text-ink-2">
              {{ current.desc }}
            </p>
          </div>
          <button
            type="button"
            class="rounded-lg px-2 py-1 text-[13px] text-ink-3 transition hover:bg-surface-2 hover:text-ink"
            aria-label="跳过引导"
            @click="emit('close')"
          >
            ✕
          </button>
        </div>

        <!-- 步骤内容卡片 -->
        <div class="grid gap-2.5 px-6 py-4">
          <div
            v-for="(item, idx) in current.points"
            :key="idx"
            class="rounded-2xl border border-line bg-surface-2/80 px-4 py-3"
          >
            <div class="text-[13px] font-semibold" :class="item.tone">
              {{ item.label }}
            </div>
            <p class="mt-1 break-all text-[12px] leading-relaxed text-ink-2">
              {{ item.detail }}
            </p>
          </div>
        </div>

        <!-- 底部进度点与操作按钮 -->
        <div class="flex flex-wrap items-center justify-between gap-3 border-t border-line bg-surface/60 px-6 py-3.5">
          <div class="flex items-center gap-1.5">
            <button
              v-for="(_, i) in steps"
              :key="i"
              type="button"
              class="h-2 rounded-full transition-all"
              :class="i === step ? 'w-6 bg-accent' : 'w-2 bg-line-2 hover:bg-ink-3'"
              :aria-label="`切换到第 ${i + 1} 步`"
              @click="step = i"
            />
          </div>

          <div class="flex flex-wrap items-center gap-2">
            <button
              type="button"
              class="btn-quiet !text-[12px]"
              @click="emit('close')"
            >
              跳过
            </button>
            <button
              v-if="step === 2"
              type="button"
              class="btn-ghost !py-1.5 !text-[12.5px]"
              @click="emit('goto-settings')"
            >
              去设置微信 / AI
            </button>
            <button
              v-if="step > 0"
              type="button"
              class="btn-ghost !py-1.5 !text-[12.5px]"
              @click="prev"
            >
              上一步
            </button>
            <button
              type="button"
              class="btn-primary !py-1.5 !text-[12.5px]"
              @click="next"
            >
              {{ isLast ? '开始使用' : '下一步' }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </transition>
</template>

<style scoped>
.guide-enter-active,
.guide-leave-active {
  transition: opacity 180ms ease;
}
.guide-enter-active .studio-card,
.guide-leave-active .studio-card {
  transition: transform 200ms cubic-bezier(0.22, 1, 0.36, 1), opacity 180ms ease;
}
.guide-enter-from,
.guide-leave-to {
  opacity: 0;
}
.guide-enter-from .studio-card {
  transform: translateY(10px) scale(0.98);
  opacity: 0;
}
</style>
