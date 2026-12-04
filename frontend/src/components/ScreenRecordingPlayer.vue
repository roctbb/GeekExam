<template>
  <section class="card mb-3">
    <div class="card-body">
      <h5>Запись экрана</h5>
      <p v-if="loading && !data" class="text-muted" role="status">Загружаем запись…</p>
      <p v-if="error" class="text-danger" role="alert">{{ error }} <button class="btn btn-sm btn-link" @click="load">Повторить</button></p>
      <template v-if="data">
        <p class="small text-muted">{{ data.pending_uploads ? 'Запись сохраняется.' : data.frames.length ? 'Запись сохранена.' : 'Сохранённых кадров нет.' }} Кадров: {{ data.frames.length }}. Время на шкале отсчитывается от начала попытки.</p>
        <div ref="viewer" class="recording-viewer" :class="{'recording-expanded':expanded}">
          <div class="recording-tools d-flex flex-wrap gap-2 align-items-center p-2">
            <label class="small d-flex align-items-center gap-2">Увеличение
              <select v-model.number="zoom" class="form-select form-select-sm" style="width:auto"><option v-for="s in [1,1.5,2,3]" :key="s" :value="s">{{ s }}×</option></select>
            </label>
            <button class="btn btn-sm btn-outline-secondary" :disabled="!data.frames.length" @click="toggleFullscreen">{{ fullscreen ? 'Выйти из полного экрана' : 'На весь экран' }}</button>
            <span class="small ms-auto">{{ clock(position) }} · {{ current ? `Кадр от ${clock(frameOffset)}` : 'Кадра нет' }}</span>
          </div>
          <p v-if="expanded" class="small text-muted px-2 mb-1">Просмотр развёрнут в окне браузера. Esc — закрыть.</p>
          <p v-if="gap || imageError" class="recording-warning p-2 mb-0" role="status">{{ imageError ? 'Кадр временно недоступен. Повторите загрузку записи.' : current ? 'В этот момент запись прервана. Показан более ранний кадр.' : 'Для выбранного момента кадра нет.' }}</p>
          <div class="recording-media">
            <img v-if="current" :key="imageVersion" :src="current.url" alt="Сохранённый экран ученика" :style="{width:`${zoom*100}%`,maxHeight:zoom === 1 ? '70vh' : 'none'}" @error="imageError = true" @load="imageError = false">
            <p v-else class="text-light p-4 mb-0">Нет кадра для выбранного момента.</p>
          </div>
          <div class="recording-controls p-2">
            <label class="form-label mt-2 w-100">{{ clock(position) }} / {{ clock(duration) }}
              <span class="recording-track" aria-hidden="true"><span v-for="(s,i) in timeline.segments" :key="i" class="recording-segment" :class="`recording-${s.kind}`" :style="{left:`${s.start/duration*100}%`,width:`${(s.end-s.start)/duration*100}%`}" /></span>
              <input v-model.number="position" type="range" min="0" :max="duration" step="1" class="form-range" aria-label="Время записи">
            </label>
            <p class="small text-muted"><span class="legend recording-gap" /> Пропуск записи <span class="legend recording-pause ms-2" /> Пауза преподавателя <span class="legend recording-network ms-2" /> Сеть не подтверждена</p>
            <div class="d-flex flex-wrap gap-2 align-items-center">
              <button class="btn btn-sm btn-primary" :disabled="!data.frames.length" @click="togglePlayback">{{ playing ? 'Пауза' : 'Смотреть' }}</button>
              <select v-model.number="speed" class="form-select form-select-sm" style="width:auto" aria-label="Скорость просмотра"><option v-for="s in [1,2,4,8]" :key="s" :value="s">{{ s }}×</option></select>
              <button class="btn btn-sm btn-outline-secondary" :disabled="loading" @click="load">{{ loading ? 'Обновляем…' : 'Обновить' }}</button>
            </div>
            <details class="mt-3"><summary>Пропуски и паузы преподавателя</summary>
              <p v-if="!data.interruptions.length && !data.pauses.length" class="small mt-2">Событий нет.</p>
              <button v-for="(e,i) in data.interruptions" :key="`gap-${i}`" class="btn btn-link btn-sm d-block" @click="seek(e.start)">{{ fmt(e.start) }} · {{ reasons[e.reason] || 'Запись не поступает' }}{{ e.end ? ` · восстановление ${fmt(e.end)}` : '' }}</button>
              <p v-for="(p,i) in data.pauses" :key="`pause-${i}`" class="small mb-1">{{ fmt(p.at) }} · {{ p.scope === 'classroom' ? 'Общая' : 'Личная' }} пауза {{ p.paused ? 'включена' : 'снята' }}</p>
            </details>
          </div>
        </div>
      </template>
    </div>
  </section>
</template>
<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import api from '../api'
import { formatDateTime as fmt } from '../utils/dates'
import { milliseconds, recordingTimeline, frameAt, isRecordingGap } from '../utils/recordingTimeline'
const props = defineProps({ attemptId: [String,Number] })
const data = ref(null), error = ref(''), imageError = ref(false), position = ref(0), playing = ref(false), speed = ref(1)
const viewer = ref(null), nativeFullscreen = ref(false), expanded = ref(false), zoom = ref(1), loading = ref(false)
const fullscreen = computed(() => nativeFullscreen.value || expanded.value)
const imageVersion = ref(0)
const timeline = computed(() => recordingTimeline(data.value))
const duration = computed(() => Math.ceil(timeline.value.duration))
const current = computed(() => frameAt(data.value?.frames || [], timeline.value.start+position.value*1000))
const frameOffset = computed(() => Math.max(0,((milliseconds(current.value?.at) ?? timeline.value.start)-timeline.value.start)/1000))
const gap = computed(() => !current.value || isRecordingGap(timeline.value,position.value))
const reasons = { capture_stopped:'Демонстрация остановлена', local_network_unconfirmed:'Связь с локальной сетью не подтверждена', no_frames:'Запись не поступает более 20 секунд' }
function clock(seconds) { return `${Math.floor(seconds/60)}:${Math.floor(seconds%60).toString().padStart(2,'0')}` }
function seek(at) { position.value = Math.min(duration.value,Math.max(0,((milliseconds(at) ?? timeline.value.start)-timeline.value.start)/1000)) }
function togglePlayback() {
  if (!playing.value && position.value >= duration.value) position.value = 0
  playing.value = !playing.value
}
async function load() {
  if (loading.value) return
  loading.value = true
  try {
    data.value = (await api.recording(props.attemptId)).data
    imageVersion.value++
    position.value = Math.min(position.value, duration.value)
    error.value = ''
  }
  catch { error.value = 'Не удалось загрузить запись.' }
  finally { loading.value = false }
}
function fullscreenChanged() { nativeFullscreen.value = document.fullscreenElement === viewer.value }
async function toggleFullscreen() {
  if (expanded.value) { expanded.value = false; return }
  try { if (nativeFullscreen.value) await document.exitFullscreen(); else await viewer.value.requestFullscreen() }
  catch { expanded.value = true }
}
function escape(event) { if (event.key === 'Escape') expanded.value = false }
let timer
onMounted(() => {
  load()
  document.addEventListener('fullscreenchange', fullscreenChanged)
  document.addEventListener('keydown', escape)
  timer = setInterval(() => {
    if (!playing.value) return
    position.value = Math.min(duration.value, position.value+speed.value)
    if (position.value >= duration.value) playing.value = false
  }, 1000)
})
onUnmounted(() => {
  clearInterval(timer)
  document.removeEventListener('fullscreenchange', fullscreenChanged)
  document.removeEventListener('keydown', escape)
})
</script>
<style scoped>
.recording-viewer { border:1px solid var(--bs-border-color);border-radius:8px;overflow:hidden;background:var(--bs-body-bg); }
.recording-media { min-height:200px;max-height:70vh;overflow:auto;background:#18202d; }
.recording-media img { display:block;margin:auto;max-width:none;object-fit:contain; }
.recording-warning { background:#fff0c2;color:#332800; }
.recording-track { display:block;position:relative;height:18px;background:var(--bs-secondary-bg);border-radius:4px;overflow:hidden; }
.recording-segment { position:absolute;height:6px; }
.recording-segment.recording-gap { top:0; }
.recording-segment.recording-pause { top:6px; }
.recording-segment.recording-network { top:12px; }
.recording-gap { background:#dc3545; }
.recording-pause { background:#3679d3; }
.recording-network { background:#e8a700; }
.legend { display:inline-block;width:10px;height:10px;border-radius:2px; }
.recording-viewer:fullscreen,.recording-expanded { border:0;border-radius:0;display:flex;flex-direction:column;overflow:auto; }
.recording-expanded { position:fixed;inset:0;z-index:1100;overscroll-behavior:contain; }
.recording-viewer:fullscreen .recording-media,.recording-expanded .recording-media { max-height:none;min-height:120px;flex:1; }
.recording-viewer:fullscreen .recording-media img,.recording-expanded .recording-media img { max-height:none !important; }
.recording-controls { flex-shrink:0; }
</style>
