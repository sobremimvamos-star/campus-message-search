<script setup>
/**
 * 提示条容器（右下角，自动消失）。
 *
 * 刻意不用 alert / 模态框：本项目第一原则是「无干扰」——
 * 抓取全程后台运行，不弹窗、不抢焦点、不遮挡用户操作。
 */
import { useUiStore } from '@/stores/ui'

const ui = useUiStore()

const STYLE = {
  info: 'border-line bg-surface text-ink-2',
  success: 'border-ok bg-ok-soft text-ok',
  warn: 'border-soon bg-soon-soft text-soon',
  error: 'border-urgent bg-urgent-soft text-urgent',
}
</script>

<template>
  <!--
    位置抬高到 bottom-24：右下角被「小通」公仔占了（52px + 20px 边距）。
    提示条压在公仔上会既挡住它、又让两条信息打架。
  -->
  <div class="pointer-events-none fixed bottom-24 right-5 z-[300] flex flex-col gap-2">
    <div
      v-for="t in ui.toasts"
      :key="t.id"
      class="pointer-events-auto fade-in max-w-[380px] rounded-[10px] border px-3.5 py-2.5
             text-[12.5px] leading-snug shadow-card"
      :class="STYLE[t.type] || STYLE.info"
      @click="ui.dismiss(t.id)"
    >
      {{ t.message }}
    </div>
  </div>
</template>
