<script setup>
/**
 * 倒计时徽标。
 *
 * 阈值见 DESIGN.md 9.3：≤3 天红、≤7 天黄、其余灰。
 * 已过期单独一档（红色 + "过期 N 天"）—— 漏看过的截止时间
 * 恰恰是这个软件最该提醒用户的东西，不能静默消失。
 */
import { computed } from 'vue'
import { BADGE_CLASS, deadlineBadge } from '@/utils/datetime'

const props = defineProps({
  deadline: { type: String, default: null },
  compact: { type: Boolean, default: false },
})

const badge = computed(() => deadlineBadge(props.deadline))
</script>

<template>
  <span
    v-if="badge"
    class="chip tnum justify-center"
    :class="[BADGE_CLASS[badge.level], compact ? 'text-[11px]' : '']"
    :title="`截止：${deadline}`"
  >
    {{ badge.text }}
  </span>
</template>
