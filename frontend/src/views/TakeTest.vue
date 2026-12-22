<template>
  <AttemptAccessGate :attempt-id="route.params.id" @ready="accessGranted" @blocked="accessReady = false" @status="accessStatus" @finished="accessFinished" />
  <div v-if="store.attempt && !networkLock && accessReady" class="ge-fade-in">
    <div class="ge-attempt-toolbar">
    <div class="ge-page-header">
      <div class="d-flex align-items-center gap-2 flex-wrap">
        <h4>{{ store.attempt.test_title }}</h4>
        <span v-if="store.attempt.practice_mode" class="badge text-bg-primary">Тренировочный режим</span>
      </div>
      <div class="d-flex align-items-center gap-3 flex-wrap">
        <span v-if="timeLeft !== null" class="ge-timer" :class="{ danger: timeLeft < 60 }">
          <AppIcon name="clock" />{{ formatTime(timeLeft) }}
        </span>
        <button class="btn btn-danger btn-sm" :disabled="uploading || finishing || saveClosed || hasRecovery || !!store.attempt.finished_at" @click="confirmFinish"><AppIcon name="finish" />{{ finishing ? 'Завершаю…' : 'Завершить' }}</button>
      </div>
    </div>

    <div v-if="presenceState.state !== 'disabled' && !store.attempt.finished_at" class="small mb-2" role="status"
      :class="presenceState.state === 'offline' ? 'text-danger' : 'text-muted'">
      {{ presenceState.state === 'offline' ? 'Нет подтверждения связи с GeekExam' : presenceState.state === 'retrying' ? 'Повторяем проверку связи с GeekExam…' : presenceState.state === 'online' ? 'Связь с GeekExam установлена' : 'Подключение к GeekExam…' }}
      <span v-if="presenceState.code"> · Код подключения: <strong>{{ presenceState.code }}</strong></span>
      <span v-if="presenceState.state === 'offline' && presenceState.lastAck"> · Последнее подтверждение: {{ new Date(presenceState.lastAck).toLocaleTimeString('ru') }}</span>
    </div>
    <p v-if="store.attempt.strict_mode && !store.attempt.finished_at" class="small text-muted mb-2">Строгий режим · Работайте с этого устройства в сети кабинета. Материалы курсов CodingProjects откроются после сдачи.</p>
    <p v-if="store.attempt.recording_required && !store.attempt.finished_at" class="small text-muted mb-2">Запись полного экрана включена · Без звука</p>
    <p v-if="checkingNetwork" class="small text-warning mb-2" role="status">Проверяем связь с кабинетом…</p>
    <div v-if="!store.attempt.finished_at && !['idle','disabled'].includes(deviceProofState)" class="small text-muted mb-2" role="status">
      {{ deviceProofState === 'bound' ? 'Устройство привязано к попытке' : deviceProofState === 'checking' ? 'Определяем устройство в сети кабинета…' : deviceProofState === 'different_device' ? 'Эта попытка уже открыта на другом устройстве. Сообщите преподавателю.' : 'Сетевое подтверждение устройства пока не получено.' }}
      <button v-if="deviceProofState === 'unavailable'" class="btn btn-link btn-sm p-0 ms-1" @click="deviceBinder?.retry()">Повторить определение</button>
    </div>
    <div v-if="saveClosed" class="alert alert-warning" role="alert">
      Тест завершён. Показанный черновик может отличаться от отправленных ответов. Скопируйте нужный текст перед выходом.
      <button class="btn btn-sm btn-outline-secondary ms-2" @click="openClosedResults">Открыть результаты</button>
    </div>
    <div v-else-if="actionError" class="alert alert-danger" role="alert">{{ actionError }}</div>
    <div class="d-flex justify-content-between align-items-center flex-wrap gap-2 mb-2">
      <span class="small">Отвечено {{ answeredCount }} из {{ store.attempt.questions.length }}</span>
      <span v-if="saveState !== 'idle'" class="small" role="status" :class="saveState === 'error' ? 'text-danger' : 'text-muted'">
        <AppIcon v-if="saveState !== 'saving'" :name="saveState === 'saved' ? 'check' : 'warning'" class="me-1" />
        {{ saveState === 'saving' ? 'Сохраняется…' : saveState === 'saved' ? 'Все изменения сохранены' : 'Не удалось сохранить ответ' }}
        <button v-if="saveState === 'error' && !saveClosed" class="btn btn-sm btn-outline-danger ms-2" @click="retrySaves">Повторить сохранение</button>
      </span>
    </div>
    <!-- Progress -->
    <div class="ge-progress">
      <div class="ge-progress-bar" :style="{ width: progressPct + '%' }" />
    </div>
    </div>
    <div v-if="hasRecovery" class="alert alert-warning" role="alert">
      Найдены несохранённые ответы с прошлого посещения. Восстановление заменит соответствующие ответы на экране.
      <div class="d-flex gap-2 flex-wrap mt-2">
        <button class="btn btn-sm btn-primary" @click="restoreDrafts">{{ saveClosed ? 'Показать черновик' : 'Восстановить ответы' }}</button>
        <button class="btn btn-sm btn-outline-secondary" @click="discardDrafts">Оставить ответы с сервера</button>
      </div>
    </div>
    <div v-if="draftWarning" class="alert alert-warning" role="alert">{{ draftWarning }}</div>

    <template v-for="(question, index) in store.attempt.questions" :key="question.id">
      <div v-if="conflicts[store.answers[question.id]?.id]" class="alert alert-warning" role="alert">
        Вопрос {{ index + 1 }}. Ответ изменён в другой вкладке. Ваш черновик остаётся в этой вкладке.
        <details><summary>Посмотреть ответ с сервера</summary>
          <pre class="text-wrap">{{ conflicts[store.answers[question.id].id].value?.text ?? conflicts[store.answers[question.id].id].value }}</pre>
        </details>
        <button class="btn btn-sm btn-outline-secondary me-2" @click="resolveConflict(store.answers[question.id], false)">Оставить ответ с сервера</button>
        <button class="btn btn-sm btn-primary" :disabled="saveClosed" @click="resolveConflict(store.answers[question.id], true)">Сохранить мой черновик</button>
      </div>
    </template>
    <!-- Question tabs -->
    <div class="ge-question-tabs">
      <button v-if="hasInstructions" type="button" class="ge-tab ge-tab-label" :class="{ active: activeTab === -1 }"
        :aria-current="activeTab === -1 ? 'step' : undefined" :disabled="uploading" @click="activeTab = -1">Пояснение</button>
      <button v-for="(q, i) in store.attempt.questions" type="button" :aria-label="`Вопрос ${i + 1}`" :aria-current="activeTab === i ? 'step' : undefined" :key="q.id" :disabled="uploading"
        class="ge-tab" :class="[activeTab === i ? 'active' : '', tabClass(q)]"
        @click="activeTab = i">
        {{ i + 1 }}
      </button>
    </div>

    <TestInstructions v-if="hasInstructions && activeTab === -1" :source="store.attempt.instructions" :disabled="uploading" @continue="activeTab = 0" />

    <!-- Active question -->
    <div v-if="currentQuestion" class="card mb-3">
      <div class="card-header d-flex justify-content-between align-items-center">
        <span>{{ currentQuestion.title }}</span>
        <span class="badge bg-secondary">{{ currentQuestion.max_points }} б.</span>
      </div>
      <div class="card-body">
        <QuestionLayout :split="currentQuestion.type === 'code_input' && currentQuestion.ui_config?.layout === 'split'">
        <template #condition><MarkdownBody class="mb-3" :source="currentQuestion.body" :copy-code="currentQuestion.type === 'code_input'" /></template>
        <div v-if="currentAnswerSizeError" class="alert alert-danger" role="alert">
          {{ currentAnswerSizeError }}. Сохранённый ответ слишком большой для открытия. Обратитесь к преподавателю.
        </div>
        <component v-else :is="usesSubmission(currentQuestion) ? SubmissionAnswer : questionComponent(currentQuestion.type)" :key="currentQuestion.id"
          :question="currentQuestion" :answer-id="currentAnswer.id" :modelValue="currentAnswer.value"
          :readonly="answerReadonly" :checkResult="hasExecutionCheck(currentQuestion) ? null : currentAnswer"
          @update:modelValue="onAnswerUpdate" @uploading="uploading = $event" />
        </QuestionLayout>
        <div v-if="!hasExecutionCheck(currentQuestion)" class="d-flex flex-wrap align-items-center gap-2 mt-2">
          <IntermediateCheckButton :question="currentQuestion" :result="currentAnswer" :allow-repeat="store.attempt.practice_mode" :readonly="uploading || answerReadonly || !!currentAnswerSizeError"
            :busy="checkingIds.has(currentQuestion.id)" @check="onIntermediateCheck" />
          <ResetTemplateButton v-if="currentQuestion.type === 'code_input' && (!usesSubmission(currentQuestion) || currentAnswer.value?.mode === 'code')" :question="currentQuestion" :model-value="currentAnswer.value"
            :readonly="uploading || answerReadonly || !!currentAnswerSizeError" @update:modelValue="onAnswerUpdate" />
        </div>
        <p v-if="store.attempt.practice_mode && currentQuestion.check_type === 'manual'" class="small text-muted mt-2 mb-2">Это задание проверит преподаватель после сдачи теста.</p>
        <p v-if="currentQuestion.allow_intermediate_check && !hasExecutionCheck(currentQuestion)" class="small text-muted mt-2 mb-2">{{ checkHint }}</p>
        <ExecutionResult v-if="hasExecutionCheck(currentQuestion)" :answer-id="currentAnswer.id" :execution-id="execution(currentQuestion.id)?.execution_id" :initial-state="execution(currentQuestion.id)?.state" :check-state="currentAnswer.check_state"
          :result="currentAnswer" :max-points="currentQuestion.max_points" :request-pending="checkingIds.has(currentQuestion.id)"
          :public-tests-url="['docker','tests_then_ai'].includes(currentQuestion.check_type) ? `/api/attempts/${store.attempt.id}/questions/${currentQuestion.id}/public-tests` : undefined" @updated="live?.refresh()">
          <template #actions>
            <IntermediateCheckButton :question="currentQuestion" :result="currentAnswer" :allow-repeat="store.attempt.practice_mode" :readonly="uploading || answerReadonly || !!currentAnswerSizeError"
              :busy="checkingIds.has(currentQuestion.id)" @check="onIntermediateCheck" />
          </template>
          <template #secondary-actions>
            <ResetTemplateButton v-if="currentQuestion.type === 'code_input' && currentAnswer.value?.mode === 'code'" :question="currentQuestion" :model-value="currentAnswer.value"
              :readonly="uploading || answerReadonly || !!currentAnswerSizeError" @update:modelValue="onAnswerUpdate" />
          </template>
          <template v-if="currentQuestion.allow_intermediate_check" #hint>{{ checkHint }}</template>
        </ExecutionResult>
        <div class="d-flex justify-content-between mt-3">
          <button class="btn btn-outline-secondary btn-sm" :disabled="uploading || (activeTab === 0 && !hasInstructions)" @click="activeTab--"><AppIcon name="arrow-left" />Назад</button>
          <button class="btn btn-outline-secondary btn-sm" :disabled="uploading || activeTab === store.attempt.questions.length - 1" @click="activeTab++">Далее<AppIcon name="arrow-right" class="ge-icon-trailing" /></button>
        </div>
      </div>
    </div>
  </div>
  <div v-else-if="networkLock && accessReady" class="alert alert-warning" role="alert">
    {{ networkLock }}
    <button class="btn btn-sm btn-outline-secondary" @click="live?.refresh()">Проверить подключение</button>
    <RouterLink to="/join" target="_blank" rel="noopener" class="btn btn-sm btn-link">Войти по коду в другой вкладке</RouterLink>
  </div>
  <div v-else-if="loadError && accessReady" class="alert alert-danger" role="alert">
    {{ loadError }}
    <RouterLink v-if="guardAccessRequired" to="/join" class="btn btn-sm btn-outline-danger">Ко входу в тест</RouterLink>
    <button v-else class="btn btn-sm btn-outline-danger" @click="loadAttempt">Повторить</button>
  </div>
  <div v-else-if="accessReady" class="text-center py-5"><div class="spinner-border" /></div>
</template>

<script setup>
import { ref, computed, provide, watch, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter, onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { io } from 'socket.io-client'
import { useAttemptStore } from '../stores/attempt'
import { useAuthStore } from '../stores/auth'
import api from '../api'
import AttemptAccessGate from '../components/AttemptAccessGate.vue'
import { screenCapture } from '../utils/screenCapture'
import { isQuestionAnswered, scoreStatus, sameAnswerValue } from '../utils/answers'
import {codeDraftForCheck} from '../utils/submissionDraft'
import { createAnswerSaver } from '../utils/answerSaver'
import { createTabAnswerDrafts } from '../utils/drafts'
import { createLiveRefresh } from '../utils/liveRefresh'
import { validateAnswerSize } from '../utils/answerLimits'
import { createAttemptTimer } from '../utils/attemptTimer'
import { createAttemptPresence } from '../utils/attemptPresence'
import { createAutoDeviceBinding, proveInClassroom } from '../utils/autoDeviceBinding'
import IntermediateCheckButton from '../components/IntermediateCheckButton.vue'
import SubmissionAnswer from '../components/SubmissionAnswer.vue'
import ExecutionResult from '../components/ExecutionResult.vue'
import QuestionLayout from '../components/QuestionLayout.vue'
import ResetTemplateButton from '../components/ResetTemplateButton.vue'
import MarkdownBody from '../components/MarkdownBody.vue'
import TestInstructions from '../components/TestInstructions.vue'
import TextInputQuestion from '../components/questions/TextInputQuestion.vue'
import CodeInputQuestion from '../components/questions/CodeInputQuestion.vue'
import TrueFalseTableQuestion from '../components/questions/TrueFalseTableQuestion.vue'
import InteractiveQuestion from '../components/questions/InteractiveQuestion.vue'
import MultiInputQuestion from '../components/questions/MultiInputQuestion.vue'
import MatrixInputQuestion from '../components/questions/MatrixInputQuestion.vue'
import ChoiceTableQuestion from '../components/questions/ChoiceTableQuestion.vue'

const questionComponents = { text_input: TextInputQuestion, code_input: CodeInputQuestion, true_false_table: TrueFalseTableQuestion, interactive: InteractiveQuestion, multi_input: MultiInputQuestion, matrix_input: MatrixInputQuestion, choice_table: ChoiceTableQuestion }

const route = useRoute()
const router = useRouter()
const store = useAttemptStore()
const presenceState = ref({ state: 'connecting', code: '', lastAck: null })
let presence
provide('strictAttempt', computed(() => Boolean(store.attempt?.strict_mode && !store.attempt.finished_at)))
const deviceProofState = ref('idle')
let deviceBinder
const activeTab = ref(0)
const checkHint = computed(() => store.attempt?.practice_mode
  ? 'Можно исправить ответ и проверить его снова. Зачтётся лучший результат.'
  : 'Зачтётся лучший результат. Неизменённый ответ при сдаче теста не перепроверяется.')
const hasInstructions = computed(() => Boolean(store.attempt?.instructions?.trim()))
watch(hasInstructions, (present, previous) => {
  if (present && !previous) activeTab.value = -1
  else if (!present && activeTab.value === -1) activeTab.value = 0
}, { immediate: true })
const timeLeft = ref(null)
const finishing = ref(false)
const uploading = ref(false)
const attemptTimer = createAttemptTimer()
let timerInterval = null, live = null, disposed = false
const saveState = ref('idle')
const actionError = ref('')
const loadError = ref('')
const networkLock = ref('')
const accessReady = ref(false)
function accessGranted() {
  accessReady.value = true
  if (!store.attempt) loadAttempt()
  else live?.refresh()
}
function accessStatus(data) {
  if (store.attempt) {
    Object.assign(store.attempt, { paused: data.paused, manual_paused: data.manual_paused, classroom_paused: data.classroom_paused })
    syncTimerFromAttempt(data)
  }
}
function accessFinished(data) {
  accessReady.value = true
  networkLock.value = ''; checkingNetwork.value = false
  if (store.attempt) showFinished(data)
  else router.replace(`/my-results/${route.params.id}`)
}
const checkingNetwork = ref(false)
let confirmedUntil = 0, connectionEpoch = 0

function strictOpen() {
  return store.attempt?.strict_mode && !store.attempt.finished_at
}

function lockStrictAttempt(error, invalidate = true) {
  if (strictOpen()) {
    if (invalidate) connectionEpoch++
    confirmedUntil = 0
    checkingNetwork.value = false
    networkLock.value = error?.response?.data?.error || 'Подключитесь с исходного устройства к сети кабинета, чтобы продолжить.'
  }
}

function connectionFailed(error) {
  if (!strictOpen()) return
  const { status, data } = error?.response || {}
  if (status === 401 || status === 404 || (status === 403 && data?.error_code !== 'guard_proof_unconfirmed')) {
    lockStrictAttempt(error)
  } else if (!networkLock.value) {
    checkingNetwork.value = true
    if (performance.now() >= confirmedUntil) lockStrictAttempt(null, false)
  }
}

function guardDenied(event) { lockStrictAttempt(event.detail) }

function confirmed(started, epoch) {
  if (!strictOpen()) return true
  if (epoch !== connectionEpoch || !navigator.onLine || performance.now() >= started + 30000) return false
  confirmedUntil = Math.max(confirmedUntil, started + 30000)
  checkingNetwork.value = false
  networkLock.value = ''
  return true
}
const guardAccessRequired = ref(false)
const saveClosed = ref(false)
const recoveredDrafts = ref({})
const hasRecovery = computed(() => Object.keys(recoveredDrafts.value).length > 0)
const draftWarning = ref('')
const checkingIds = ref(new Set())
const answerReadonly = computed(() => !accessReady.value || !!store.attempt?.paused || !!store.attempt?.finished_at || finishing.value || saveClosed.value || timeLeft.value === 0 || hasRecovery.value)
const drafts = createTabAnswerDrafts(`geekexam:answers:${useAuthStore().user.id}:${route.params.id}`)
let leaveUnsaved = false
function draftStored(ok) {
  draftWarning.value = ok ? '' : 'Не удалось сохранить резервный черновик в браузере. Не закрывайте страницу, пока ответы не отправлены на сервер.'
}
const conflicts = ref({})
const saver = createAnswerSaver(async (id, value) => {
  const started = performance.now(), epoch = connectionEpoch
  try {
    if (conflicts.value[id]) throw new Error('answer_conflict')
    const answer = Object.values(store.answers).find(item => item.id === id)
    const { data } = await api.saveAnswer(id, value, answer.value_revision)
    if (Number.isInteger(data?.value_revision)) store.updateAnswer(answer.question_id, { value_revision: data.value_revision })
    confirmed(started, epoch)
    draftStored(drafts.acknowledge(id, value))
  } catch (e) {
    if (epoch === connectionEpoch && (!e.response || e.response.data?.error_code?.startsWith('guard_') || e.response.status >= 500)) connectionFailed(e)
    if (e.response?.data?.error_code === 'answer_conflict') conflicts.value[id] = e.response.data
    if (e?.response?.data?.error_code === 'attempt_finished') { saveClosed.value = true; stopTimer() }
    throw e
  }
}, state => { saveState.value = state })
let autoFinishAttempted = false
let nextFinishRetryAt = 0

const currentQuestion = computed(() => store.attempt?.questions[activeTab.value])
const currentAnswer = computed(() => store.answers[currentQuestion.value?.id] || {})
const currentAnswerSizeError = computed(() => {
  if (!currentQuestion.value) return ''
  try { validateAnswerSize(currentAnswer.value.value, currentQuestion.value); return '' }
  catch (error) { return error.message }
})

const unansweredNumbers = computed(() => (store.attempt?.questions || [])
  .flatMap((q, i) => isQuestionAnswered(q, store.answers[q.id]?.value) ? [] : [i + 1]))
const answeredCount = computed(() => (store.attempt?.questions.length || 0) - unansweredNumbers.value.length)
const progressPct = computed(() => store.attempt?.questions.length
  ? Math.round(answeredCount.value / store.attempt.questions.length * 100) : 0)

function usesSubmission(q) { return !!q.submission_config }
function hasExecutionCheck(q) { return ['docker','ai','tests_then_ai'].includes(q.check_type) }
function execution(qid) { return store.attempt?.executions?.find(e => e.question_id === qid) }
function questionComponent(type) { return questionComponents[type] || TextInputQuestion }

function tabClass(question) {
  const a = store.answers[question.id]
  if (!a) return ''
  if (a.check_state === 'checked' || (store.attempt.practice_mode && a.check_state === 'intermediate')) {
    return scoreStatus(a.points, question.max_points).tab
  }
  return isQuestionAnswered(question, a.value) ? 'answered' : ''
}

function formatTime(s) { return `${Math.floor(s/60)}:${(s%60).toString().padStart(2,'0')}` }

function onAnswerUpdate(value) {
  if (answerReadonly.value) return
  try { validateAnswerSize(value, currentQuestion.value) }
  catch (error) { actionError.value = error.message; return }
  const questionId = currentQuestion.value.id
  const prev = currentAnswer.value

  // Only reset stale check results when the value actually changed.
  // Comparing by JSON handles table/object answers (arrays, dicts).
  const valueChanged = JSON.stringify(prev.value) !== JSON.stringify(value)
  const patch = valueChanged
    ? { value, check_state: 'pending', points: null, check_comment: null }
    : { value }

  store.updateAnswer(questionId, patch)
  if (valueChanged) {
    draftStored(drafts.set(prev.id, value))
    saver.schedule(prev.id, value)
    if (timeLeft.value !== null && timeLeft.value <= 10) saver.flush().catch(() => {})
  }
}

async function onIntermediateCheck() {
  const question = currentQuestion.value
  const questionId = question.id
  if (uploading.value || answerReadonly.value || checkingIds.value.has(questionId)) return
  checkingIds.value.add(questionId)
  actionError.value = ''
  let previous
  try {
    const displayed = codeDraftForCheck(question,currentAnswer.value.value)
    if (displayed && !sameAnswerValue(displayed,currentAnswer.value.value)) onAnswerUpdate(displayed)
    await saver.flush()
    if (answerReadonly.value) return
    previous = { ...store.answers[questionId] }
    store.updateAnswer(questionId, { check_state: 'checking', points: null, check_comment: null })
    await api.checkAnswer(previous.id)
    await live?.refresh()
  } catch (e) {
    const current = store.answers[questionId]
    if (previous && sameAnswerValue(current.value, previous.value) && current.check_state === 'checking') {
      store.updateAnswer(questionId, { check_state: previous.check_state, check_comment: previous.check_comment, points: previous.points })
    }
    actionError.value = e?.response?.data?.error || 'Не удалось сохранить или проверить ответ. Проверьте соединение и повторите.'
  } finally { checkingIds.value.delete(questionId) }
}

function showFinished(data) {
  screenCapture.dispose()
  presence?.stop()
  deviceBinder?.stop()
  store.attempt.finished_at = data.finished_at || store.attempt.finished_at || new Date().toISOString()
  stopTimer()
  live?.stop()
  if (saver.hasPending() || hasRecovery.value || saveClosed.value) {
    saveClosed.value = true
    finishing.value = false
  } else {
    router.replace(`/my-results/${route.params.id}`)
  }
}

async function doFinish() {
  if (uploading.value) { actionError.value = 'Дождитесь окончания загрузки файлов.'; autoFinishAttempted = false; return }
  if (finishing.value || hasRecovery.value) return
  finishing.value = true
  actionError.value = ''
  try { await saver.flush() } catch {
    if (timeLeft.value !== 0 && !saveClosed.value) {
      finishing.value = false
      actionError.value = 'Ответы не сохранены. Повторите сохранение перед завершением теста.'
      return
    }
    // A failed last save must not keep an expired attempt editable. Preserve
    // its draft, but still request finalization of the server's saved answers.
    saveClosed.value = true
  }
  try {
    if (timeLeft.value === null || timeLeft.value > 2) await screenCapture.flush()
    await api.finishAttempt(route.params.id)
    showFinished({})
  } catch (e) {
    if (e?.response?.status === 422) showFinished({})
    else {
      finishing.value = false
      autoFinishAttempted = false
      nextFinishRetryAt = Date.now() + 5000
      actionError.value = 'Не удалось завершить тест. Проверьте соединение и повторите.'
    }
  }
}

async function confirmFinish() {
  if (uploading.value || finishing.value) return
  const skipped = unansweredNumbers.value
  const summary = `Отвечено ${answeredCount.value} из ${store.attempt.questions.length}.`
    + (skipped.length ? `\nНе завершены вопросы № ${skipped.join(', ')}.` : '')
  if (!confirm(`${summary}\nЗавершить тест? Это действие нельзя отменить.`)) return
  await doFinish()
}

function resolveConflict(answer, keepLocal) {
  const other = conflicts.value[answer.id]
  if (!other) return
  delete conflicts.value[answer.id]
  store.updateAnswer(answer.question_id, { value_revision: other.value_revision })
  if (keepLocal) {
    retrySaves()
  } else {
    saver.discard(answer.id)
    draftStored(drafts.acknowledge(answer.id, answer.value))
    store.updateAnswer(answer.question_id, { value: other.value, points: null, check_state: 'pending', check_comment: null })
    live?.refresh()
  }
}

async function retrySaves() {
  actionError.value = ''
  try { await saver.flush() } catch {
    if (!Object.keys(conflicts.value).length) actionError.value = 'Не удалось сохранить ответы. Проверьте соединение и повторите.'
  }
}

function beforeUnload(event) {
  if (leaveUnsaved || (!uploading.value && !saver.hasPending() && !hasRecovery.value)) return
  event.preventDefault()
  event.returnValue = ''
}

async function beforeLeave() {
  if (uploading.value) { actionError.value = 'Дождитесь окончания загрузки файлов перед выходом.'; return false }
  if (leaveUnsaved) return true
  if (hasRecovery.value) return confirm('Покинуть страницу? Несохранённые ответы останутся в черновике этого браузера.')
  if (!saver.hasPending()) return true
  try { await saver.flush(); return true } catch {
    actionError.value = 'Не удалось сохранить ответы. Повторите сохранение перед выходом.'
    return false
  }
}
onBeforeRouteLeave(beforeLeave)
onBeforeRouteUpdate(beforeLeave)

function restoreDrafts() {
  const entries = recoveredDrafts.value
  recoveredDrafts.value = {}
  for (const [id, entry] of Object.entries(entries)) {
    const answer = Object.values(store.answers).find(a => String(a.id) === id)
    if (!answer) continue
    const question = store.attempt.questions.find(q => q.id === answer.question_id)
    try { validateAnswerSize(entry.value, question) }
    catch (error) { actionError.value = error.message; continue }
    store.updateAnswer(answer.question_id, { value: entry.value, check_state: 'pending', points: null, check_comment: null })
    if (!saveClosed.value && !store.attempt.finished_at && timeLeft.value !== 0) saver.schedule(answer.id, entry.value)
  }
  if (!saveClosed.value && !store.attempt.finished_at && timeLeft.value !== 0) retrySaves()
  else {
    saveClosed.value = true
    if (!store.attempt.finished_at) doFinish()
  }
}

function discardDrafts() {
  if (!confirm('Удалить найденный черновик и оставить ответы с сервера?')) return
  recoveredDrafts.value = {}
  draftStored(drafts.clear())
  if (store.attempt.finished_at) { saveClosed.value = false; showFinished(store.attempt) }
  else if (timeLeft.value === 0) doFinish()
}

function openClosedResults() {
  if (!confirm('Последние изменения не сохранены. Открыть результаты и покинуть эту страницу?')) return
  leaveUnsaved = true
  router.push(`/my-results/${route.params.id}`)
}

function syncTimerFromAttempt(attempt) {
  attemptTimer.sync(attempt)
  updateTimeLeft()
}

function updateTimeLeft() {
  if (strictOpen() && !networkLock.value && performance.now() >= confirmedUntil) lockStrictAttempt(null, false)
  if (finishing.value) return
  const remaining = attemptTimer.remaining()
  timeLeft.value = remaining
  if (remaining === 0 && !autoFinishAttempted && Date.now() >= nextFinishRetryAt) { autoFinishAttempted = true; doFinish() }
}

function mergeSnapshot(data) {
  if (!data) return
  if (strictOpen() && !data.finished_at && saveState.value === 'error' && !saveClosed.value && timeLeft.value !== 0) retrySaves()
  if (data.unchanged) { syncTimerFromAttempt(data); return }
  // Do not replace typed values with an HTTP response that started before a
  // local edit/save. Only adopt check results for the exact displayed answer.
  Object.assign(store.attempt, data)
  for (const answer of data.answers) {
    const local = store.answers[answer.question_id]
    if (local && !saver.hasPending(answer.id) && answer.value_revision > local.value_revision) {
      store.updateAnswer(answer.question_id, answer)
    } else if (local && !saver.hasPending(answer.id) && sameAnswerValue(local.value, answer.value)) {
      // The backend keeps an active attempt ungraded (pending). Its HTTP
      // snapshot must not erase a matching intermediate result from Socket.IO.
      const preserveResult = !data.finished_at && answer.check_state === 'pending'
        && ['intermediate', 'error'].includes(local.check_state)
      if (!preserveResult && !(answer.value_revision < local.value_revision)) store.updateAnswer(answer.question_id, answer)
    }
  }
  if (data.finished_at) showFinished(data)
  else syncTimerFromAttempt(data)
}

function onOnline() {
  presence?.ping()
  if (!saveClosed.value && timeLeft.value !== 0 && saver.hasPending()) retrySaves()
  if (timeLeft.value === 0 && !store.attempt?.finished_at) doFinish()
}
function onVisibilityChange() {
  presence?.ping()
  if (document.hidden && !saveClosed.value && saver.hasPending()) saver.flush().catch(() => {})
}

function startTimer(attempt) {
  syncTimerFromAttempt(attempt)
  stopTimer()
  timerInterval = setInterval(updateTimeLeft, 1000)
}

function stopTimer() {
  clearInterval(timerInterval)
  timerInterval = null
}

async function loadAttempt() {
  loadError.value = ''
  guardAccessRequired.value = false
  const started = performance.now(), epoch = connectionEpoch
  try { await store.load(route.params.id) } catch (error) {
    guardAccessRequired.value = error.response?.data?.error_code === 'guard_authorization_required'
    loadError.value = guardAccessRequired.value ? error.response.data.error : 'Не удалось загрузить тест.'
    return
  }
  if (disposed) return
  if (!confirmed(started, epoch)) lockStrictAttempt()
  const savedDrafts = drafts.entries()
  for (const answer of Object.values(store.answers)) {
    const draft = savedDrafts[answer.id]
    if (!draft || !Object.hasOwn(draft, 'value')) continue
    if (sameAnswerValue(answer.value, draft.value)) draftStored(drafts.acknowledge(answer.id, draft.value))
    else recoveredDrafts.value[answer.id] = draft
  }
  startTimer(store.attempt)
  if (store.attempt.finished_at) { showFinished(store.attempt); return }
  presence?.stop()
  deviceBinder?.stop()
  let presenceStorage
  try { presenceStorage = window.sessionStorage } catch { /* Private mode can block storage. */ }
  deviceBinder = store.attempt.guard_required && !store.attempt.strict_mode ? createAutoDeviceBinding({
    start: async data => (await api.startDeviceProof(route.params.id,data)).data,
    finish: async data => (await api.finishDeviceProof(route.params.id,data)).data,
    onChange: value => { deviceProofState.value = value.state },
  }) : null
  presence = createAttemptPresence({
    attemptId: route.params.id,
    register: async data => (await api.registerPresence(route.params.id, data)).data,
    heartbeat: async data => (await api.heartbeat(route.params.id, data)).data,
    storage: presenceStorage, visible: () => document.visibilityState === 'visible',
    onChange: value => { presenceState.value = value },
    onReady: (value, renew) => deviceBinder?.begin(value, renew),
  })
  presence.start()
  live = createLiveRefresh({
    socket: io({ path: '/socket.io', transports:['websocket'], autoConnect: false }),
    proveSocket: proveInClassroom,
    room: `attempt_${route.params.id}`,
    fetchSnapshot: async conditional => {
      const started = performance.now(), epoch = connectionEpoch
      try {
        const revision = conditional && !networkLock.value && !checkingNetwork.value ? store.attempt?.revision : undefined
        const { data } = await api.getAttempt(route.params.id, revision)
        if (disposed) return
        if (data.finished_at) { networkLock.value = ''; checkingNetwork.value = false; return data }
        if (confirmed(started, epoch)) return data
      } catch (error) {
        if (!disposed && epoch === connectionEpoch) connectionFailed(error)
        throw error
      }
    },
    applySnapshot: mergeSnapshot,
    applyAnswerUpdate: payload => {
      const answer = store.answers[payload?.question_id]
      if (answer && !saver.hasPending(answer.id) && Object.hasOwn(payload, 'checked_value')) {
        store.applyWsUpdate(payload)
      }
    },
    shouldPoll: joined => !store.attempt?.finished_at && (strictOpen() || !joined),
    interval: strictOpen() ? 12000 + Math.random() * 3000 : 5000, retryInterval: 3500, pollOnError: false,
  })
  live.start({ hasSnapshot: true })
}

onMounted(() => {
  store.attempt = null
  window.addEventListener('beforeunload', beforeUnload)
  window.addEventListener('online', onOnline)
  window.addEventListener('offline', lockStrictAttempt)
  window.addEventListener('geekexam:guard-denied', guardDenied)
  document.addEventListener('visibilitychange', onVisibilityChange)
})

onUnmounted(() => {
  screenCapture.dispose()
  presence?.stop()
  deviceBinder?.stop()
  disposed = true
  stopTimer()
  saver.dispose()
  window.removeEventListener('beforeunload', beforeUnload)
  window.removeEventListener('online', onOnline)
  window.removeEventListener('offline', lockStrictAttempt)
  window.removeEventListener('geekexam:guard-denied', guardDenied)
  document.removeEventListener('visibilitychange', onVisibilityChange)
  live?.stop()
})
</script>
