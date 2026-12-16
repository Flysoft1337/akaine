<script setup lang="ts">
import { ref, watch } from 'vue'
import { portalApi } from '../api'
import { recent } from '../recent'

const props = defineProps<{ modelValue: string; listId: string }>()
defineEmits<{ (e: 'update:modelValue', value: string): void }>()
const options = ref<string[]>([])
watch(() => props.modelValue, (text, _, cleanup) => {
  options.value = []
  const query = text.trim()
  if (!query || query.length > 48) return
  const controller = new AbortController()
  const timer = setTimeout(async () => {
    try {
      const result = await portalApi.searchPlayers(query, 6, controller.signal)
      if (!controller.signal.aborted) options.value = result.items.map(p => p.name)
    } catch {}
  }, 300)
  cleanup(() => { clearTimeout(timer); controller.abort() })
})
</script>

<template>
  <input v-bind="$attrs" :value="modelValue" :list="listId" autocomplete="off"
    @input="$emit('update:modelValue', ($event.target as HTMLInputElement).value)" />
  <datalist :id="listId">
    <option v-for="item in modelValue ? options : recent.searched" :key="item" :value="item" />
  </datalist>
</template>
