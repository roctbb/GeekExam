<template>
  <section v-if="!ready" class="card mx-auto my-3" style="max-width:640px" role="status">
    <div class="card-body">
      <p v-if="info?.test_title" class="small text-muted mb-2">{{ info.test_title }}</p>
      <h5>{{ info?.paused ? 'Преподаватель приостановил работу' : titles[step] }}</h5>
      <p v-if="remaining !== null" class="fw-semibold">Осталось {{ Math.floor(remaining / 60) }}:{{ String(remaining % 60).padStart(2, '0') }}</p>
      <p v-if="info?.paused">Таймер приостановлен. Дождитесь продолжения от преподавателя. {{ info.recording_required ? (needsScreen ? 'Восстановите запись экрана.' : 'Запись экрана продолжается.') : '' }}</p>
      <template v-if="!info?.paused || needsScreen">
        <p v-if="step === 'screen'">Выберите «Весь экран». {{ info?.paused ? 'Таймер останется на паузе до продолжения преподавателем.' : 'После подтверждения записи сервером задания снова откроются. Таймер продолжает идти.' }}</p>
        <p v-else-if="step === 'network'">Подключитесь к сети кабинета и проверьте разрешение доступа к локальной сети в настройках сайта рядом с адресом страницы. Проверка повторится автоматически.</p>
        <p v-else-if="step === 'connection'">Соединение прервано. Проверьте подключение к Wi-Fi. Повторяем проверку; черновики сохраняются в этой вкладке.</p>
        <p v-else-if="step === 'service'">Сервер пока не подтвердил готовность. Повторяем проверку. Если ожидание затянулось, сообщите преподавателю.</p>
        <p v-else>Подтверждаем условия работы перед открытием заданий…</p>
      </template>
      <p v-if="error" class="text-danger mt-2 mb-0">{{ error }}</p>
      <div class="d-flex flex-wrap gap-3 align-items-center mt-3">
        <button v-if="!info?.paused || needsScreen" class="btn btn-primary" :disabled="busy || step === 'checking' || (step === 'screen' && !preparation)" @click="retry">{{ busy || step === 'checking' ? 'Проверяем…' : step === 'screen' ? 'Разрешить запись экрана' : 'Повторить проверку' }}</button>
        <button v-if="info && !info.finished_at" class="btn btn-sm btn-outline-danger" @click="finish">Завершить тест с сохранёнными ответами</button>
      </div>
    </div>
  </section>
</template>

<script setup>
import { ref, onMounted, onUnmounted } from 'vue'
import api from '../api'
import { captureSupportError, screenCapture } from '../utils/screenCapture'
import { createAttemptTimer } from '../utils/attemptTimer'
const props = defineProps({ attemptId: [String, Number] })
const emit = defineEmits(['ready', 'blocked', 'status', 'finished'])
const info = ref(null), ready = ref(false), busy = ref(false), error = ref(''), step = ref('checking')
const titles = { checking:'Проверяем доступ к заданиям', screen:'Разрешите запись полного экрана', network:'Подтвердите доступ к локальной сети', connection:'Нет соединения', service:'Ожидаем восстановления сервиса' }
const needsScreen = ref(false)
const remaining = ref(null), countdown = createAttemptTimer()
let timer, clockTimer, disposed = false, checking = false
const preparation = ref(null)
function setReady(value) {
  if (ready.value === value) return
  ready.value = value
  emit(value ? 'ready' : 'blocked')
}
async function check(force = false) {
  if (checking || disposed || (busy.value && !force)) return
  checking = true
  try {
    const { data } = await api.attemptControl(props.attemptId)
    if (disposed) return
    info.value = data; countdown.sync(data); remaining.value = countdown.remaining(); emit('status', data)
    if (data.finished_at) { ready.value = true; emit('finished', data); return }
    error.value = ''
    const captureReady = !data.recording_required || (screenCapture.ready() && data.recording_ready)
    needsScreen.value = data.recording_required && !captureReady
    if (!captureReady) {
      step.value = 'screen'
      const unsupported = captureSupportError()
      error.value = unsupported || screenCapture.state.error
      if (!unsupported && !preparation.value && !screenCapture.ready()) preparation.value = (await api.startScreen(props.attemptId)).data.screen_recording
    }
    setReady(!data.paused && captureReady)
  } catch (e) {
    if (disposed) return
    step.value = e.response?.data?.error_code?.startsWith('guard_') ? 'network' : !e.response ? 'connection' : 'service'
    error.value = e.response?.data?.error || (step.value === 'connection' ? 'Не удалось связаться с сервером.' : 'Проверка временно недоступна.')
    preparation.value = null; setReady(false)
  } finally { checking = false }
}
async function retry() {
  if (busy.value) return
  busy.value = true; error.value = ''
  try {
    if (step.value === 'screen' && preparation.value) {
      const pending = preparation.value; preparation.value = null
      await screenCapture.start(pending)
    }
    await check(true)
  } catch (e) { error.value = e.response?.data?.error || screenCapture.state.error || e.message }
  finally { busy.value = false }
}
async function finish() {
  if (!confirm('Завершить тест? Несохранённые в этой вкладке изменения останутся в черновике.')) return
  try { await screenCapture.flush(); await api.finishAttempt(props.attemptId); ready.value = true; emit('finished', {}) }
  catch (e) { error.value = e.response?.data?.error || 'Не удалось завершить тест.' }
}
function captureChanged() {
  if (screenCapture.state.phase === 'idle' || info.value?.finished_at) return
  if (info.value?.recording_required && !screenCapture.ready()) { needsScreen.value = true; setReady(false); step.value = 'screen' }
}
function blocked() { setReady(false); check() }
onMounted(() => {
  check(); timer = setInterval(check, 5000)
  clockTimer = setInterval(() => { remaining.value = countdown.remaining() }, 1000)
  window.addEventListener('geekexam:screen-state', captureChanged)
  window.addEventListener('geekexam:attempt-blocked', blocked)
})
onUnmounted(() => {
  disposed = true; clearInterval(timer); clearInterval(clockTimer)
  window.removeEventListener('geekexam:screen-state', captureChanged)
  window.removeEventListener('geekexam:attempt-blocked', blocked)
})
</script>
