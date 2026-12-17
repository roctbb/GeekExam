<template>
  <div class="ge-join-card card ge-fade-in">
    <div class="card-body p-4">
      <div class="ge-join-icon"><AppIcon name="key" /></div>
      <h4 class="fw-bold mb-1">Войти в тест</h4>
      <p v-if="testTitle" class="fw-semibold mb-3">{{ testTitle }}</p>
      <ol v-if="step !== 'code'" class="list-unstyled d-flex justify-content-center align-items-center gap-2 small text-muted mb-3" aria-label="Этапы входа">
        <li>Код ✓</li><li aria-hidden="true">→</li><li :class="{'fw-semibold text-primary':step === 'network'}" :aria-current="step === 'network' ? 'step' : undefined">Сеть {{ step === 'screen' ? '✓' : '' }}</li><li aria-hidden="true">→</li><li :class="{'fw-semibold text-primary':step === 'screen'}" :aria-current="step === 'screen' ? 'step' : undefined">Экран</li>
      </ol>
      <template v-if="step === 'code'">
        <p class="text-muted small mb-4">Введите код от преподавателя</p>
        <input v-model="code" type="text" class="form-control form-control-lg text-uppercase mb-3"
          placeholder="КОД" maxlength="20" :disabled="loading" @keyup.enter="join" />
      </template>
      <template v-else-if="step === 'network'">
        <h5>1. Доступ к локальной сети</h5>
        <p>Подключитесь к сети кабинета и разрешите браузеру доступ к локальной сети. Это нужно для подтверждения устройства через Guard.</p>
        <p class="small text-muted">Если ранее нажали «Запретить», откройте настройки сайта рядом с адресом страницы и разрешите доступ к локальной сети. Затем повторите проверку.</p>
      </template>
      <template v-else>
        <h5>2. Запись полного экрана</h5>
        <p>Выберите «Весь экран» и разрешите демонстрацию. Запись без звука доступна преподавателю для разбора контрольной и хранится 90 дней.</p>
        <p class="small text-muted">Окно и вкладка не подходят. {{ resuming ? 'Вы продолжаете прежнюю попытку. Таймер не сбрасывается.' : 'Таймер начнётся после подтверждения записи сервером.' }}</p>
      </template>
      <div v-if="error" class="alert alert-danger py-2 small" role="alert">{{ error }}</div>
      <button class="btn btn-primary btn-lg w-100" :disabled="loading" @click="advance">
        <span v-if="loading" class="spinner-border spinner-border-sm me-1" />
        <AppIcon v-else name="play" />
        {{ loading ? 'Проверяем…' : step === 'network' ? 'Разрешить доступ и проверить сеть' : step === 'screen' ? 'Разрешить запись экрана' : 'Продолжить' }}
      </button>
      <button v-if="step !== 'code'" class="btn btn-link w-100 mt-2" :disabled="loading" @click="backToCode">Назад · Изменить код</button>
      <RouterLink to="/my-results" class="ge-join-results"><AppIcon name="results" />Мои результаты</RouterLink>
    </div>
  </div>
</template>

<script setup>
import { ref, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import api from '../api'
import { proveInClassroom, waitForGuardPolicy } from '../utils/autoDeviceBinding'
import { captureSupportError, screenCapture } from '../utils/screenCapture'
import { createRecordingJoin, JoinChanged } from '../utils/recordingJoin'

const router = useRouter()
const code = ref('')
const error = ref('')
const loading = ref(false)
const checkingGuard = ref(false)
const step = ref('code')
const testTitle = ref(''), resuming = ref(false)
let pending, leaving = false

async function receive(data) {
  if (data.test_title) testTitle.value = data.test_title
  if (data.resuming !== undefined) resuming.value = data.resuming
  if (data.guard_proof) {
    if (data.record_screen_required) {
      const unsupported = captureSupportError()
      if (unsupported) { error.value = unsupported; return }
      const enteredCode = code.value
      pending = createRecordingJoin(data.guard_proof, proof => api.joinTest(enteredCode, proof))
      step.value = 'network'
    }
    else await receive((await confirmGuard(code.value, data.guard_proof)).data)
  }
  else if (data.attempt_id) { leaving = true; router.push(`/attempt/${data.attempt_id}`) }
}
function backToCode() {
  screenCapture.dispose()
  pending = null; error.value = ''; testTitle.value = ''; step.value = 'code'; resuming.value = false
}

async function advance() {
  if (step.value === 'code') return join()
  if (loading.value) return
  loading.value = true; error.value = ''
  try {
    if (step.value === 'network') {
      await pending.checkNetwork()
      step.value = 'screen'
    } else {
      await screenCapture.start({ prepare: pending.prepare })
      const result = await api.joinTest(code.value, { recording_id: screenCapture.state.id })
      await receive(result.data)
    }
  } catch (e) {
    const message = e.response?.data?.error || (step.value === 'screen' && screenCapture.state.error) || e.message || 'Разрешение не получено. Повторите проверку.'
    if (e instanceof JoinChanged || e.response?.data?.error_code?.startsWith('guard_') || e.response?.data?.error_code === 'screen_required' || e.response?.status === 410) {
      backToCode()
      if (e instanceof JoinChanged && e.attemptId) return receive({ attempt_id: e.attemptId })
    } else if (step.value === 'screen') {
      screenCapture.dispose()
      if (pending.needsNetwork()) step.value = 'network'
    }
    error.value = message
  } finally { loading.value = false; checkingGuard.value = false }
}
onUnmounted(() => { if (!leaving) screenCapture.dispose() })

async function confirmGuard(enteredCode, { ticket, items }) {
  checkingGuard.value = true
  const proof = await proveInClassroom({ ticket, items })
  return waitForGuardPolicy(() => api.joinTest(enteredCode, proof))
}

async function join() {
  if (loading.value) return
  error.value = ''
  loading.value = true
  try {
    const enteredCode = code.value
    let { data } = await api.joinTest(enteredCode)
    await receive(data)
  } catch (e) {
    const data = e.response?.data
    if (data?.attempt_id) {
      try {
        const { data: attempt } = await api.getAttempt(data.attempt_id)
        if (attempt.finished_at) router.push(`/my-results/${data.attempt_id}`)
        else router.push(`/attempt/${data.attempt_id}`)
      } catch (failure) {
        if (failure.response?.data?.error_code === 'guard_authorization_required') error.value = failure.response.data.error
        else router.push(`/my-results/${data.attempt_id}`)
      }
    } else error.value = data?.error || (checkingGuard.value ? 'Не удалось проверить устройство в сети кабинета.' : 'Не удалось войти в тест.')
  } finally {
    loading.value = false
    checkingGuard.value = false
  }
}
</script>
