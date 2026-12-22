<script setup>
/**
 * 分类标签。固定配色映射见 utils/category.js。
 *
 * clickable 时是一颗可点的按钮（详情里用于修正分类）。
 */
import { computed } from 'vue'
import { categoryStyle } from '@/utils/category'

const props = defineProps({
  category: { type: String, default: '' },
  clickable: { type: Boolean, default: false },
})

const style = computed(() => categoryStyle(props.category))
</script>

<template>
  <component
    :is="clickable ? 'button' : 'span'"
    v-if="category"
    class="chip"
    :class="[style.tag, clickable && 'hover:ring-1 hover:ring-current']"
  >
    {{ category }}
  </component>
</template>
