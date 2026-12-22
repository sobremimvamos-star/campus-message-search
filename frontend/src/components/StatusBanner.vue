<script setup>
/**
 * 顶部软提示条。
 *
 * 只在"需要告诉用户一件事，但不该打断他"的时候出现：
 *   · 尚未登录（但已缓存内容可看）→ 提示 + 去登录
 *   · 被安全策略拦截              → 说明会降频重试，用户无需操作
 *   · 未配置大模型 Key            → 说明正在用规则引擎兜底，功能仍完整
 *
 * 认证**明确失效**时不走这里 —— 那种情况由 LoginGate 整页接管。
 */
import { computed } from 'vue'
import { useSystemStore } from '@/stores/system'

const emit = defineEmits(['login', 'settings'])

const system = useSystemStore()

const banners = computed(() => {
  const list = []

  if (system.authState === 'unknown') {
    list.push({
      key: 'unknown',
      tone: 'warn',
      text: '尚未登录校园统一身份认证，当前显示的是已缓存的通知。登录后可自动同步最新内容。',
      action: '去登录',
      event: 'login',
    })
  }

  if (system.wafBlocked) {
    list.push({
      key: 'waf',
      tone: 'warn',
      text: '访问被学校站点的安全策略拦截，程序会自动降低频率重试。这不是故障，你无需操作。',
    })
  }

  if (!system.llmConfigured) {
    list.push({
      key: 'llm',
      tone: 'info',
      text: '未配置大模型 API Key，正在用内置规则引擎做分类与截止时间抽取。软件功能完整可用，配置后可获得更好的摘要质量。',
      action: '去设置',
      event: 'settings',
    })
  }

  /*
   * 桌面壳启动时的环境提示（见 desktop/app.py）。
   *
   * 最典型的是"没装 Chromium"—— 打包后的 exe 不带浏览器二进制，
   * 而打包后控制台是隐藏的，所以这个提示必须显示在界面里。
   */
  const envNotice = system.health?.notice
  if (envNotice) {
    list.push({
      key: 'env',
      tone: 'warn',
      text: envNotice,
    })
  }

  return list
})

// ⚠️ 不用 border-soon/40 这类透明度修饰符：
// 颜色值来自 CSS 变量（var(--soon)），Tailwind 无法注入 alpha 通道。
// 用浅底 + 常规边框，效果一样干净。
const TONE = {
  info: 'bg-surface-2 text-ink-2 border-line',
  warn: 'bg-soon-soft text-soon border-line',
  error: 'bg-urgent-soft text-urgent border-line',
}
</script>

<template>
  <div v-if="banners.length" class="flex flex-none flex-col">
    <div
      v-for="b in banners"
      :key="b.key"
      class="flex items-center gap-2.5 border-b px-[22px] py-2 text-[12px]"
      :class="TONE[b.tone]"
    >
      <span class="flex-1 leading-snug">{{ b.text }}</span>
      <button
        v-if="b.action"
        class="flex-none whitespace-nowrap underline hover:opacity-80"
        @click="emit(b.event)"
      >
        {{ b.action }}
      </button>
    </div>
  </div>
</template>
