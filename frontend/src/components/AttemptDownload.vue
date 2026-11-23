<template>
  <a v-if="path" :href="path" target="_blank" rel="noopener" @click="download"><slot /></a>
  <span v-if="error" class="text-danger small ms-2" role="alert">{{ error }}</span>
</template>

<script setup>
import { computed, inject, ref } from 'vue'
import api from '../api'

const props = defineProps({ url: String, filename: String })
const error = ref('')
const strict = inject('strictAttempt', ref(false))
const path = computed(() => {
  try {
    const target = new URL(props.url, location.origin)
    if (target.origin === location.origin && target.pathname.startsWith('/api/')) return target.pathname + target.search
  } catch { /* The server supplied an invalid file link. */ }
  return null
})

async function download(event) {
  if (!strict.value) return
  event.preventDefault()
  error.value = ''
  try {
    const { data } = await api.download(path.value)
    const blobUrl = URL.createObjectURL(data)
    const link = document.createElement('a')
    link.href = blobUrl
    link.download = props.filename?.split('/').pop() || 'data.bin'
    link.click()
    setTimeout(() => URL.revokeObjectURL(blobUrl), 60000)
  } catch (failure) {
    error.value = failure.response?.data?.error || 'Не удалось скачать файл.'
  }
}
</script>
