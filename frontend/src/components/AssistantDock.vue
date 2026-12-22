<script setup>
/**
 * 公仔的挂载点：右下角常驻的按钮 + 展开后的面板。
 *
 * 为什么合成一个组件：按钮和面板的位置关系是固定的
 * （面板从按钮上方展开），拆开会让"谁管位置"变得含糊。
 */
import { onMounted } from 'vue'
import AssistantPanel from './AssistantPanel.vue'
import Mascot from './Mascot.vue'
import { useAssistantStore } from '@/stores/assistant'

const assistant = useAssistantStore()

onMounted(() => assistant.loadStatus())
</script>

<template>
  <AssistantPanel />

  <!-- 常驻按钮 -->
  <button
    class="glass-stage fixed bottom-5 right-5 z-[230] h-[52px] w-[52px] rounded-full
           p-2.5 shadow-drawer transition
           hover:border-accent active:scale-95"
    :title="
      assistant.urgentCount > 0
        ? `小通：有 ${assistant.urgentCount} 条 3 天内截止`
        : assistant.soonCount > 0
          ? `小通：有 ${assistant.soonCount} 条本周内截止`
          : '小通：有问题问我'
    "
    :aria-expanded="assistant.open"
    @click="assistant.toggle()"
  >
    <Mascot
      :state="assistant.mascotState"
      :count="assistant.badgeCount"
      :tone="assistant.badgeTone"
    />
  </button>
</template>
