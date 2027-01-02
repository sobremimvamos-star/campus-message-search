<script setup>
/**
 * Stripe / Vercel / Raycast 级鼠标追踪聚光灯 & 玻璃边缘折射 Bento 容器。
 * 当鼠标滑过卡片时，同时照亮内部柔光层和外圈 1.5px 棱镜玻璃边缘。
 */
import { ref } from 'vue'

defineProps({
  interactive: { type: Boolean, default: true },
  prism: { type: Boolean, default: false },
})

const rootEl = ref(null)
const mx = ref(-400)
const my = ref(-400)
const inside = ref(false)

function onMove(e) {
  const el = rootEl.value
  if (!el) return
  const rect = el.getBoundingClientRect()
  mx.value = e.clientX - rect.left
  my.value = e.clientY - rect.top
}
</script>

<template>
  <div
    ref="rootEl"
    class="glass-stage relative overflow-hidden transition-all duration-200"
    :class="[
      interactive && 'hover:-translate-y-0.5 hover:border-line-2',
      prism && 'glass-prism',
    ]"
    @mousemove="onMove"
    @mouseenter="inside = true"
    @mouseleave="inside = false"
  >
    <!-- 鼠标跟随内表面聚光晕层（自身裁圆角，允许卡片外溢下拉菜单） -->
    <div
      class="pointer-events-none absolute inset-0 overflow-hidden rounded-[inherit] transition-opacity duration-300"
      :style="{
        opacity: inside ? 1 : 0,
        background: `radial-gradient(380px circle at ${mx}px ${my}px, var(--spotColor), transparent 72%)`,
      }"
    />

    <!-- 鼠标跟随玻璃边框边缘高光折射（1.5px Mask Border） -->
    <div
      class="rim-glow pointer-events-none absolute inset-0 rounded-[inherit] p-[1.5px] transition-opacity duration-300"
      :style="{
        opacity: inside ? 1 : 0,
        background: `radial-gradient(240px circle at ${mx}px ${my}px, var(--rimColor), transparent 72%)`,
      }"
    />

    <div class="relative z-10 h-full">
      <slot />
    </div>
  </div>
</template>

<style scoped>
.rim-glow {
  -webkit-mask:
    linear-gradient(#fff 0 0) content-box,
    linear-gradient(#fff 0 0);
  -webkit-mask-composite: xor;
  mask:
    linear-gradient(#fff 0 0) content-box,
    linear-gradient(#fff 0 0);
  mask-composite: exclude;
}
</style>
