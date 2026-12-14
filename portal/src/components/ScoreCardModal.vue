<script setup lang="ts">
import { ref, watch } from 'vue'

const props = defineProps<{
  open: boolean
  title: string
  imageUrl: string
  downloadUrl: string
}>()

const emit = defineEmits<{
  close: []
}>()

const loading = ref(true)
const failed = ref(false)

watch(
  [() => props.open, () => props.imageUrl],
  ([isOpen]) => {
    if (isOpen) {
      loading.value = true
      failed.value = false
    }
  },
)

function onLoad() {
  loading.value = false
  failed.value = false
}

function onError() {
  loading.value = false
  failed.value = true
}
</script>

<template>
  <div v-if="open" class="modal-backdrop" @click.self="emit('close')">
    <div class="modal-body">
      <div class="modal-header">
        <strong>{{ title }}</strong>
        <div style="display: flex; gap: 8px">
          <a
            v-if="downloadUrl && !failed"
            class="btn btn-sm btn-primary"
            :href="downloadUrl"
            download
          >
            下载原图
          </a>
          <button class="btn btn-sm" type="button" @click="emit('close')">关闭</button>
        </div>
      </div>
      <div v-if="loading && !failed" style="text-align: center; padding: 36px; color: var(--text-dim)">
        正在生成成绩图...
      </div>
      <div v-if="failed" class="alert alert-error">
        成绩图加载失败，请稍后重试。
      </div>
      <img
        v-show="!loading && !failed"
        class="render-preview"
        :src="imageUrl"
        :alt="title"
        @load="onLoad"
        @error="onError"
      />
    </div>
  </div>
</template>
