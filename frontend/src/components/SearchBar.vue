<script setup>
/**
 * 搜索框。
 *
 * 300ms 防抖：中文输入法在拼音阶段会连续触发 input 事件，
 * 不防抖的话每敲一个字母就打一次接口（FTS5 查询 + 计数）。
 */
import { onBeforeUnmount, ref, watch } from 'vue'

const props = defineProps({
  modelValue: { type: String, default: '' },
  placeholder: { type: String, default: '搜索通知标题、发布单位、正文…' },
})

const emit = defineEmits(['update:modelValue', 'submit'])

const local = ref(props.modelValue)
let timer = null

watch(
  () => props.modelValue,
  (v) => {
    if (v !== local.value) local.value = v
  }
)

function onInput() {
  clearTimeout(timer)
  timer = setTimeout(() => emit('update:modelValue', local.value), 300)
}

/** 回车立即搜，不等防抖。 */
function onEnter() {
  clearTimeout(timer)
  emit('update:modelValue', local.value)
  emit('submit', local.value)
}

function clear() {
  clearTimeout(timer)
  local.value = ''
  emit('update:modelValue', '')
}

onBeforeUnmount(() => clearTimeout(timer))
</script>

<template>
  <label
    class="flex min-w-[200px] max-w-[440px] flex-1 items-center gap-2 rounded-full
           border border-line bg-surface-2 px-3.5 py-1.5
           transition focus-within:border-accent focus-within:bg-surface focus-within:ring-4 focus-within:ring-accent-soft"
  >
    <svg class="h-3.5 w-3.5 flex-none text-ink-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
      <circle cx="11" cy="11" r="8" />
      <line x1="21" y1="21" x2="16.65" y2="16.65" />
    </svg>
    <input
      v-model="local"
      class="min-w-0 flex-1 bg-transparent text-[13px] outline-none placeholder:text-ink-3"
      :placeholder="placeholder"
      @input="onInput"
      @keydown.enter="onEnter"
    />
    <button
      v-if="local"
      class="text-[15px] leading-none text-ink-3 hover:text-ink"
      title="清除"
      @click="clear"
    >
      ✕
    </button>
  </label>
</template>
