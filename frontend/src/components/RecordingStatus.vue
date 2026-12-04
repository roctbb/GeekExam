<template>
  <span v-if="!required" class="text-muted">—</span>
  <span v-else-if="stale || !value" class="badge bg-secondary">Нет свежих данных</span>
  <span v-else>
    <span class="badge" :class="tones[value.state] || 'bg-secondary'" :title="value.last_frame_at ? `Последний кадр: ${fmt(value.last_frame_at)}` : ''">{{ labels[value.state] || 'Нет свежих данных' }}</span>
    <span v-if="value.lan_unconfirmed_since && value.state !== 'finished'" class="d-block small text-warning mt-1">Сеть не подтверждена</span>
  </span>
</template>
<script setup>
import { formatDateTime as fmt } from '../utils/dates'
defineProps({ required:Boolean, value:Object, stale:Boolean })
const labels = {recording:'Идёт запись', stopped:'Прервана', stale:'Нет свежих кадров', waiting:'Ожидаем экран', finished:'Завершена'}
const tones = {recording:'bg-success', stopped:'bg-danger', stale:'bg-warning text-dark', waiting:'bg-secondary', finished:'bg-secondary'}
</script>
