<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  rawPtt: number
  display: string
}>()

const tierClass = computed(() => {
  const p = props.rawPtt
  if (p < 0) return 'ptt-off'
  if (p >= 1300) return 'ptt-7'
  if (p >= 1250) return 'ptt-6'
  if (p >= 1200) return 'ptt-5'
  if (p >= 1100) return 'ptt-4'
  if (p >= 1000) return 'ptt-3'
  if (p >= 700) return 'ptt-2'
  if (p >= 350) return 'ptt-1'
  return 'ptt-0'
})
</script>

<template>
  <span class="ptt-badge" :class="tierClass">
    <span>PTT</span>
    <span>{{ display }}</span>
  </span>
</template>
