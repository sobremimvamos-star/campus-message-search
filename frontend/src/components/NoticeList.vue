<script setup>
/**
 * 通知列表容器：骨架屏 / 空状态 / 加载更多。
 *
 * 空状态刻意分成两种（见 DESIGN.md 9.2「空状态」）：
 *   · 库里就是空的       → 引导去登录或导入（首次使用）
 *   · 有筛选条件但没结果 → 提示清除筛选
 * 混在一起会让用户以为软件坏了。
 */
import NoticeCard from './NoticeCard.vue'

defineProps({
  items: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
  loadingMore: { type: Boolean, default: false },
  hasMore: { type: Boolean, default: false },
  filtered: { type: Boolean, default: false },
  activeId: { type: [Number, null], default: null },
  error: { type: String, default: '' },
})

defineEmits(['open', 'more', 'clear-filters', 'login', 'import'])
</script>

<template>
  <div class="pb-6">
    <!-- 加载首屏：骨架屏 -->
    <div v-if="loading" class="flex flex-col gap-3">
      <div
        v-for="i in 5"
        :key="i"
        class="glass-card rounded-[20px] px-5 py-4"
      >
        <div class="skeleton mb-2.5 h-4 w-4/5" />
        <div class="skeleton mb-2.5 h-3 w-2/5" />
        <div class="skeleton h-3 w-3/5" />
      </div>
    </div>

    <!-- 错误 -->
    <div
      v-else-if="error"
      class="glass-card rounded-[24px] px-6 py-12 text-center"
    >
      <p class="mb-1.5 text-[13px] text-urgent">加载失败</p>
      <p class="text-[12.5px] text-ink-3">{{ error }}</p>
    </div>

    <!-- 有筛选但没结果 -->
    <div
      v-else-if="!items.length && filtered"
      class="glass-card rounded-[24px] px-6 py-14 text-center"
    >
      <p class="mb-3 text-[13.5px] text-ink-2">没有符合条件的通知</p>
      <button class="btn-ghost" @click="$emit('clear-filters')">清除筛选条件</button>
    </div>

    <!-- 库是空的 -->
    <div
      v-else-if="!items.length"
      class="glass-card rounded-[26px] px-6 py-16 text-center"
    >
      <p class="mb-1.5 text-[15px] font-semibold text-ink">还没有任何通知</p>
      <p class="mx-auto mb-5 max-w-[400px] text-[13px] leading-relaxed text-ink-3">
        校园通知需要登录后才能抓取。登录一次，本次使用期间会自动同步；
        也可以直接把通知内容粘贴进来。
      </p>
      <div class="flex justify-center gap-2.5">
        <button class="btn-primary" @click="$emit('login')">打开登录窗口</button>
        <button class="btn-ghost" @click="$emit('import')">手动粘贴导入</button>
      </div>
    </div>

    <!-- 列表：独立悬浮玻璃卡片流 -->
    <template v-else>
      <div class="flex flex-col gap-3">
        <NoticeCard
          v-for="n in items"
          :key="n.id"
          :notice="n"
          :active="n.id === activeId"
          @open="$emit('open', $event)"
        />
      </div>

      <div v-if="hasMore" class="mt-4 text-center">
        <button class="btn-ghost" :disabled="loadingMore" @click="$emit('more')">
          {{ loadingMore ? '加载中…' : '加载更多' }}
        </button>
      </div>
      <p v-else class="mt-5 text-center text-[11.5px] text-ink-3">— 已经到底了 —</p>
    </template>
  </div>
</template>
