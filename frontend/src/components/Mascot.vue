<script setup>
/**
 * 「小通」—— 应用里的 AI 公仔。
 *
 * =====================================================================
 * 为什么是一个"通知单"造型
 * =====================================================================
 *
 * 不画猫、不画机器人，画**一张活过来的通知单**：
 * 圆角方形 + 右上角折角 + 两只眼睛。
 *
 * 理由：这个应用的定位是「信息不遗漏」，公仔的职责是**提醒**。
 * 造型直接指向"通知"本身，用户一眼就知道它是干什么的 ——
 * 而不是"这个可爱的吉祥物是哪来的"。
 *
 * =====================================================================
 * 表情即状态（这是它比普通聊天按钮强的地方）
 * =====================================================================
 *
 *   idle      常态，轻微呼吸
 *   soon      有 7 天内截止（但不紧急）→ 眼睛微睁 + 琥珀色角标 + 轻摆
 *   alert     有 3 天内截止 → 睁大眼睛 + 红色角标 + 明显晃动
 *   thinking  正在查 → 眼睛变成半闭
 *   happy     刚帮上忙 → 眯眼笑
 *   worried   出错了 → 眼睛下垂
 *
 * 关键是 **alert 与 soon 分两档**：
 *   如果所有"7 天内截止"都触发同样的着急表现，
 *   用户天天看着它晃，很快就不当回事了（警报疲劳）。
 *   真正值得打断用户的只有 ≤3 天的那几条。
 *
 * =====================================================================
 * 实现约束
 * =====================================================================
 *
 * - 纯 SVG，不依赖任何图片资源（打包体积 + 主题适配）
 * - 颜色全部走 CSS 变量，深浅主题自动跟随
 * - 动效克制，且尊重 prefers-reduced-motion（全局样式里已处理）
 */
import { computed } from 'vue'

const props = defineProps({
  state: { type: String, default: 'idle' },   // idle|soon|alert|thinking|happy|worried
  /** 角标数字（通常是几天内截止的条数）。0 表示不显示。 */
  count: { type: Number, default: 0 },
  /** 角标颜色：urgent 红 / soon 琥珀。与列表里的倒计时徽标同一套语义色。 */
  tone: { type: String, default: 'urgent' },
})

const alert = computed(() => props.state === 'alert')
const soon = computed(() => props.state === 'soon')

/** 眼睛的绘制参数随状态变化。 */
const eyes = computed(() => {
  switch (props.state) {
    case 'thinking':
      // 半闭：像在思考
      return { ry: 1.6, cy: 33 }
    case 'happy':
      // 眯眼笑 —— 用弧线代替圆
      return { arc: true }
    case 'worried':
      return { ry: 3.2, cy: 34.5 }
    case 'alert':
      return { ry: 5.4, cy: 32 }
    case 'soon':
      // 比常态稍睁，但不至于像 alert 那样瞪大
      return { ry: 4.9, cy: 32.8 }
    default:
      return { ry: 4.4, cy: 33 }
  }
})
</script>

<template>
  <div class="relative select-none">
    <!-- 角标：紧急截止数量 -->
    <transition
      enter-active-class="transition duration-200"
      enter-from-class="scale-0 opacity-0"
      leave-active-class="transition duration-150"
      leave-to-class="scale-0 opacity-0"
    >
      <span
        v-if="count > 0"
        class="tnum absolute -right-1 -top-1 z-10 flex h-[18px] min-w-[18px] items-center
               justify-center rounded-full px-1 text-[11px] font-bold
               text-white shadow-sm ring-2 ring-canvas"
        :class="tone === 'urgent' ? 'bg-urgent' : 'bg-soon'"
      >
        {{ count > 99 ? '99+' : count }}
      </span>
    </transition>

    <svg
      viewBox="0 0 64 64"
      class="h-full w-full overflow-visible"
      :class="
        alert
          ? 'animate-mascot-alert'
          : soon
            ? 'animate-mascot-soon'
            : 'animate-mascot-idle'
      "
      role="img"
      :aria-label="alert ? `小通，有 ${count} 条即将截止` : '小通'"
    >
      <!-- 身体：一张折了角的通知单 -->
      <path
        d="M22 11 H43 L57 25 V40 C57 48.8 49.8 56 41 56 H23 C14.2 56 7 48.8 7 40
           V24 C7 16.8 12.8 11 20 11 Z"
        fill="var(--accent)"
      />
      <!-- 折角：比身体浅一点，读起来才像"翻起来的一页" -->
      <path d="M43 11 L57 25 H46 C44.3 25 43 23.7 43 22 Z" fill="var(--accentText)" />

      <!-- 眼睛 -->
      <template v-if="eyes.arc">
        <!-- 眯眼笑：两段上凸的弧 -->
        <path d="M19 34 Q24 29 29 34" fill="none" stroke="#fff" stroke-width="2.6"
              stroke-linecap="round" />
        <path d="M35 34 Q40 29 45 34" fill="none" stroke="#fff" stroke-width="2.6"
              stroke-linecap="round" />
      </template>
      <template v-else>
        <ellipse cx="24" :cy="eyes.cy" rx="3.6" :ry="eyes.ry" fill="#fff" />
        <ellipse cx="40" :cy="eyes.cy" rx="3.6" :ry="eyes.ry" fill="#fff" />
        <!-- 高光：让眼睛有神，很小的一个点就够 -->
        <circle v-if="state !== 'thinking'" cx="25.4" :cy="eyes.cy - 1.4" r="1.1"
                fill="var(--accent)" opacity="0.55" />
        <circle v-if="state !== 'thinking'" cx="41.4" :cy="eyes.cy - 1.4" r="1.1"
                fill="var(--accent)" opacity="0.55" />
      </template>

      <!-- 嘴：只在 alert / happy 时出现，平时留白更干净 -->
      <path
        v-if="state === 'alert'"
        d="M29 42 Q32 39.4 35 42"
        fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" opacity="0.85"
      />
      <path
        v-else-if="state === 'happy'"
        d="M28 41 Q32 45 36 41"
        fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" opacity="0.85"
      />
      <path
        v-else-if="state === 'worried'"
        d="M28 43.5 Q32 41 36 43.5"
        fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" opacity="0.7"
      />
    </svg>
  </div>
</template>

<style scoped>
/* 呼吸：极轻的缩放，长时间盯着不烦 */
@keyframes mascot-idle {
  0%, 100% { transform: scale(1) translateY(0); }
  50%      { transform: scale(1.025) translateY(-1px); }
}
.animate-mascot-idle {
  animation: mascot-idle 3.6s ease-in-out infinite;
}

/* 着急：比呼吸明显，但仍不做夸张弹跳 */
@keyframes mascot-alert {
  0%, 100% { transform: scale(1) rotate(0deg); }
  25%      { transform: scale(1.05) rotate(-2.5deg); }
  75%      { transform: scale(1.05) rotate(2.5deg); }
}
.animate-mascot-alert {
  animation: mascot-alert 1.6s ease-in-out infinite;
}

/*
 * 临近（4~7 天）：只是轻微摆动，幅度和频率都低于 alert。
 * 这一档是"提醒但不打断" —— 真正需要用户立刻注意的只有 ≤3 天。
 */
@keyframes mascot-soon {
  0%, 100% { transform: translateY(0) rotate(0deg); }
  50%      { transform: translateY(-1.5px) rotate(-1.2deg); }
}
.animate-mascot-soon {
  animation: mascot-soon 2.8s ease-in-out infinite;
}
</style>
