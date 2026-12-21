<template>
  <div class="ge-page-header">
    <div>
      <h4>Запись экрана<span v-if="data?.user_name"> — {{ data.user_name }}</span></h4>
      <p v-if="data?.test_title" class="text-muted mb-0">{{ data.test_title }} · {{ fmt(data.started_at) }}</p>
    </div>
    <div class="d-flex flex-wrap gap-2">
      <RouterLink v-if="data?.test_id" :to="`/admin/tests/${data.test_id}/results`" class="btn btn-sm btn-outline-secondary"><AppIcon name="results" />Результаты теста</RouterLink>
      <RouterLink :to="`/admin/attempts/${attemptId}`" class="btn btn-sm btn-outline-primary"><AppIcon name="open" />Работа ученика</RouterLink>
    </div>
  </div>
  <section class="card mb-3" aria-label="Просмотр записи">
    <div class="card-body">
      <p v-if="loading && !data" class="text-muted" role="status">Загружаем запись…</p>
      <p v-if="error && !data" class="text-danger" role="alert">{{ error }} <button class="btn btn-sm btn-link" @click="load()">Повторить</button></p>
      <p v-if="data?.required === false" class="mb-0">Для этой попытки запись экрана не требовалась.</p>
      <template v-else-if="data">
        <p class="small text-muted"><template v-if="!active">{{ !data.frames.length ? 'Сохранённых кадров нет.' : data.pending_uploads ? 'Запись доступна. Идёт перенос в хранилище.' : 'Запись сохранена.' }} </template>Время на шкале отсчитывается от начала попытки.</p>
        <div ref="viewer" class="recording-viewer" :class="{'recording-expanded':expanded}">
          <div class="recording-tools d-flex flex-wrap gap-2 align-items-center p-2">
            <button v-if="active" class="btn btn-sm" :class="live ? 'btn-danger' : 'btn-outline-danger'" :aria-pressed="live" @click="enterLive">Прямой эфир</button>
            <button class="btn btn-sm btn-primary" :disabled="!data.frames.length" @click="togglePlayback">{{ playing ? 'Пауза' : 'Смотреть' }}</button>
            <label class="small d-flex align-items-center gap-2">Скорость
              <select v-model.number="speed" class="form-select form-select-sm" style="width:auto" aria-label="Скорость просмотра" :disabled="live"><option v-for="s in [1,2,4,8]" :key="s" :value="s">{{ s }}×</option></select>
            </label>
            <label class="small d-flex align-items-center gap-2">Увеличение
              <select v-model.number="zoom" class="form-select form-select-sm" style="width:auto"><option v-for="s in [1,1.5,2,3]" :key="s" :value="s">{{ s }}×</option></select>
            </label>
            <button class="btn btn-sm btn-outline-secondary" :disabled="!data.frames.length" @click="toggleFullscreen">{{ fullscreen ? 'Выйти из полного экрана' : 'На весь экран' }}</button>
            <span class="small ms-auto">{{ clock(position) }} / {{ clock(duration) }} · {{ current?.video_ms ? 'Видео' : current ? `Кадр от ${clock(frameOffset)}` : 'Кадра нет' }}</span>
            <button class="btn btn-sm btn-outline-secondary" :disabled="loading" @click="load()">{{ loading ? 'Обновляем…' : 'Обновить' }}</button>
          </div>
          <p v-if="expanded" class="small text-muted px-2 mb-1">Просмотр развёрнут в окне браузера. Esc — закрыть.</p>
          <p v-if="error" class="recording-warning p-2 mb-0" role="alert">{{ error }} <button class="btn btn-sm btn-link" @click="load()">Повторить</button></p>
          <p v-else-if="mediaWarning" class="recording-warning p-2 mb-0" role="status">{{ mediaWarning }}</p>
          <div class="recording-media">
            <video v-for="item in videoFrames" :key="imageVersion + item.url" v-show="item === current"
              :src="item.url" :data-url="item.url" muted playsinline preload="auto" aria-label="Запись экрана ученика"
              :style="mediaStyle" @loadedmetadata="syncVideo" @loadeddata="syncVideo" @error="item === current && (imageError = true)" />
            <img v-if="current && !current.video_ms" :key="imageVersion" :src="current.url" alt="Сохранённый экран ученика" :style="mediaStyle" @error="imageError = true" @load="imageError = false">
            <p v-if="!current" class="text-light p-4 mb-0">{{ live ? 'Ждём первый кадр…' : 'Нет кадра для выбранного момента.' }}</p>
          </div>
          <div class="recording-controls p-2">
            <label class="form-label mt-2 w-100">
              <span class="recording-track" aria-hidden="true"><span v-for="(s,i) in timeline.segments" :key="i" class="recording-segment" :class="`recording-${s.kind}`" :style="{left:`${s.start/duration*100}%`,width:`${(s.end-s.start)/duration*100}%`}" /></span>
              <input :value="position" type="range" min="0" :max="duration" step="0.5" class="form-range" aria-label="Время записи" @input="seekTo($event.target.valueAsNumber)">
            </label>
            <p class="small text-muted d-flex flex-wrap gap-2">
              <span><span class="legend recording-gap" /> Пропуск записи</span>
              <span><span class="legend recording-pause" /> Пауза преподавателя</span>
              <span><span class="legend recording-network" /> Сеть не подтверждена</span>
            </p>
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
import { ref, shallowRef, computed, watch, onMounted, onUnmounted } from 'vue'
import api from '../api'
import { formatDateTime as fmt } from '../utils/dates'
import { milliseconds, recordingTimeline, frameIndexAt, isRecordingGap } from '../utils/recordingTimeline'
const props = defineProps({ attemptId: [String,Number] })
const data = shallowRef(null), error = ref(''), imageError = ref(false), position = ref(0), playing = ref(false), speed = ref(1)
const viewer = ref(null), nativeFullscreen = ref(false), expanded = ref(false), zoom = ref(1), loading = ref(false)
const live = ref(false)
const active = computed(() => data.value?.required && data.value.finished_at === null)
const fullscreen = computed(() => nativeFullscreen.value || expanded.value)
const imageVersion = ref(0)
const timeline = computed(() => recordingTimeline(data.value))
const duration = computed(() => Math.ceil(timeline.value.duration))
const mediaStyle = computed(() => ({width:`${zoom.value*100}%`,maxHeight:zoom.value === 1 ? 'var(--media-height)' : 'none'}))
const index = computed(() => frameIndexAt(data.value?.frames || [], timeline.value.start+position.value*1000))
const current = computed(() => live.value ? data.value?.frames.at(-1) : data.value?.frames[index.value])
const videoFrames = computed(() => {
  // Prefetch at most one neighbour, only during playback.
  const next = playing.value ? data.value?.frames[index.value+1] : null
  return [current.value, next].filter(item => item?.video_ms)
})
const frameOffset = computed(() => Math.max(0,((milliseconds(current.value?.at) ?? timeline.value.start)-timeline.value.start)/1000))
const gap = computed(() => !current.value || isRecordingGap(timeline.value,position.value))
const mediaWarning = computed(() => {
  if (imageError.value) return 'Фрагмент временно недоступен. Обновите запись.'
  if (live.value) {
    if (current.value && data.value.interruptions.some(event => !event.end && event.reason !== 'local_network_unconfirmed')) {
      return 'Новые кадры не поступают. Показан последний полученный кадр.'
    }
  } else if (current.value && gap.value) {
    return 'В этот момент запись прервана. Показан более ранний кадр.'
  }
  return ''
})
function syncVideo() {
  if (!current.value?.video_ms) return
  const media = [...(viewer.value?.querySelectorAll('video') || [])].find(el => el.dataset.url === current.value.url)
  if (!media || media.error) { if (media?.error) imageError.value = true; return }
  if (media.readyState < 1) return
  const end = current.value.video_ms/1000-.01
  const offset = live.value ? end : Math.max(0, Math.min(position.value-frameOffset.value, end))
  if (Math.abs(media.currentTime-offset) > (playing.value ? .28 : .02)) media.currentTime = offset
  media.playbackRate = speed.value
  if (!playing.value || gap.value || offset >= current.value.video_ms/1000-.01) media.pause()
  else if (media.paused && !media.ended) media.play().catch(() => {})
}
watch(() => current.value?.url, () => { imageError.value = false })
watch([current, live, playing, speed, gap, imageVersion], syncVideo, { flush: 'post' })
const reasons = { capture_stopped:'Демонстрация остановлена', local_network_unconfirmed:'Связь с локальной сетью не подтверждена', no_frames:'Запись не поступает более 20 секунд' }
function clock(seconds) { return `${Math.floor(seconds/60)}:${Math.floor(seconds%60).toString().padStart(2,'0')}` }
function seek(at) {
  seekTo(((milliseconds(at) ?? timeline.value.start)-timeline.value.start)/1000)
}
function seekTo(seconds) {
  live.value = false
  position.value = Math.min(duration.value, Math.max(0, seconds))
  syncVideo()
}
function togglePlayback() {
  live.value = false
  if (!playing.value && position.value >= duration.value) position.value = 0
  playing.value = !playing.value
}
function enterLive() {
  live.value = true
  playing.value = false
  position.value = duration.value
  load(true)
}
const REFRESH_INTERVAL_MS = 3000
let refreshTimer, request
async function load(automatic = false) {
  if (request) return
  clearTimeout(refreshTimer)
  const controller = new AbortController()
  request = controller
  loading.value = !automatic
  try {
    const snapshot = (await api.recording(props.attemptId, controller.signal)).data
    if (controller.signal.aborted) return
    const firstLoad = !data.value
    data.value = snapshot
    if (!automatic || imageError.value) {
      imageError.value = false
      imageVersion.value++
    }
    position.value = live.value || (firstLoad && active.value) ? duration.value : Math.min(position.value, duration.value)
    if (firstLoad || !active.value) live.value = Boolean(active.value)
    error.value = ''
  }
  catch {
    if (!controller.signal.aborted) error.value = data.value ? 'Не удалось обновить запись.' : 'Не удалось загрузить запись.'
  }
  finally {
    request = null
    loading.value = false
    if (!controller.signal.aborted && active.value) refreshTimer = setTimeout(() => load(true), REFRESH_INTERVAL_MS)
  }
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
  let last = performance.now()
  timer = setInterval(() => {
    const now = performance.now(), elapsed = (now-last)/1000
    last = now
    if (!playing.value) return
    position.value = Math.min(duration.value, position.value+elapsed*speed.value)
    syncVideo()
    if (position.value >= duration.value) playing.value = false
  }, 100)
})
onUnmounted(() => {
  clearInterval(timer)
  clearTimeout(refreshTimer)
  request?.abort()
  document.removeEventListener('fullscreenchange', fullscreenChanged)
  document.removeEventListener('keydown', escape)
})
</script>
<style scoped>
.recording-viewer { border:1px solid var(--bs-border-color);border-radius:8px;overflow:hidden;background:var(--bs-body-bg); }
.recording-media { --media-height:clamp(280px,calc(100dvh - 14rem),75vh);max-height:var(--media-height);overflow:auto;background:#18202d; }
.recording-media :is(img,video) { display:block;margin:auto;max-width:none;object-fit:contain; }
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
.recording-viewer:fullscreen .recording-media,.recording-expanded .recording-media { --media-height:100%;max-height:none;min-height:120px;flex:1; }
.recording-controls { flex-shrink:0; }
</style>
