<template>
  <div v-if="attempt" class="ge-fade-in">
    <div v-if="loadError" class="alert alert-danger" role="alert">{{ loadError }} <button class="btn btn-outline-danger btn-sm" @click="loadResult">Повторить</button></div>
    <div class="ge-page-header">
      <h4>{{ attempt.test_title }}</h4>
      <span v-if="attempt.is_checked" class="ge-score">{{ attempt.total_points }} / {{ attempt.max_points }}</span>
      <span v-else class="badge bg-info text-dark"><span class="spinner-border spinner-border-sm me-1" /> Проверяется</span>
    </div>

    <div v-if="attempt.topic_summary?.length" class="card mb-3">
      <div class="card-header">Темы</div>
      <div class="card-body p-0">
        <table class="table mb-0">
          <thead>
            <tr>
              <th>Тема</th>
              <th class="text-end">Баллы</th>
              <th class="text-end">Верно</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in attempt.topic_summary" :key="row.topic">
              <td>{{ row.topic }}</td>
              <td class="text-end">{{ formatScore(row.points) }} / {{ formatScore(row.max_points) }}</td>
              <td class="text-end">{{ row.percent }}%</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <div v-for="(q, i) in attempt.questions" :key="q.id" class="card mb-3">
      <div class="card-header d-flex justify-content-between align-items-center">
        <span>{{ numberedQuestionTitle(q.title, i) }}</span>
        <template v-if="answer(q.id)?.check_state === 'checked'">
          <span class="badge" :class="scoreStatus(answer(q.id).points, q.max_points).badge">
            {{ scoreStatus(answer(q.id).points, q.max_points).label }} · {{ answer(q.id).points }}/{{ q.max_points }}
          </span>
        </template>
        <span v-else-if="answer(q.id)?.check_state === 'checking'" class="badge bg-info text-dark">проверяется</span>
        <span v-else class="badge bg-secondary">—/{{ q.max_points }}</span>
      </div>
      <div class="card-body">
        <p v-if="answer(q.id)?.best_attempt_credited" class="small text-muted">Зачтена лучшая проверенная попытка. Ниже — её ответ и результат.</p>
        <MarkdownBody v-if="q.body" class="mb-2" :source="q.body" compact />
        <div class="mb-2">
          <strong class="small">Ваш ответ:</strong>
          <ExecutionResult v-if="executionId(q.id)" :answer-id="answer(q.id)?.id" :execution-id="executionId(q.id)" :initial-state="execution(q.id)?.state" :check-state="answer(q.id)?.check_state" @updated="live.refresh()" />
          <SubmissionAnswer v-else-if="q.submission_config" :question="q" :answer-id="answer(q.id)?.id" :model-value="answer(q.id)?.value" readonly />
          <pre v-else-if="q.type === 'code_input'" class="ge-code mt-1">{{ answer(q.id)?.value?.code || '—' }}</pre>
          <div v-else-if="q.type === 'true_false_table'" class="mt-1">
            <TrueFalseTableQuestion :question="q" :modelValue="answer(q.id)?.value" :readonly="true" :checkResult="null" />
          </div>
          <div v-else-if="q.type === 'choice_table'" class="mt-1">
            <ChoiceTableQuestion :question="q" :modelValue="answer(q.id)?.value" :readonly="true" :checkResult="null" />
          </div>
          <MatrixInputQuestion v-else-if="q.type === 'matrix_input'" :question="q" :modelValue="answer(q.id)?.value" :readonly="true" />
          <MultiInputQuestion v-else-if="q.type === 'multi_input'" :question="q" :modelValue="answer(q.id)?.value" :readonly="true" />
          <div v-else class="ge-answer-text mt-1">{{ answer(q.id)?.value?.text || '—' }}</div>
        </div>
        <template v-if="q.check_config && answer(q.id)?.check_state === 'checked' && answer(q.id)?.points < q.max_points">
          <div v-if="q.check_type === 'exact' && q.check_config.answer !== undefined" class="ge-check success">
            <AppIcon name="circle-check" /> Правильный ответ: <strong>{{ q.check_config.answer }}</strong>
          </div>
          <div v-else-if="q.check_type === 'exact' && q.check_config.answers" class="ge-check success">
            <AppIcon name="circle-check" /> <span v-for="field in (q.ui_config?.fields || [])" :key="field.name" class="me-2">
              <span class="ge-markdown-inline" v-mathjax v-html="markdownInline(field.label || field.name)" />:
              <strong>{{ q.check_config.answers[field.name] }}</strong>
            </span>
          </div>
        </template>
        <CheckResult :result="answer(q.id)" :max-points="q.max_points" />
      </div>
    </div>
  </div>
  <div v-else-if="loadError" class="alert alert-danger" role="alert">{{ loadError }} <button class="btn btn-outline-danger btn-sm" @click="loadResult">Повторить</button></div>
  <div v-else class="text-center py-5"><div class="spinner-border" /></div>
</template>

<script setup>
import { vMathjax } from '../utils/mathjax'
import { ref, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { io } from 'socket.io-client'
import api from '../api'
import SubmissionAnswer from '../components/SubmissionAnswer.vue'
import ExecutionResult from '../components/ExecutionResult.vue'
import { createLiveRefresh } from '../utils/liveRefresh'
import { numberedQuestionTitle, scoreStatus } from '../utils/answers'
import CheckResult from '../components/CheckResult.vue'
import MatrixInputQuestion from '../components/questions/MatrixInputQuestion.vue'
import MultiInputQuestion from '../components/questions/MultiInputQuestion.vue'
import MarkdownBody from '../components/MarkdownBody.vue'
import TrueFalseTableQuestion from '../components/questions/TrueFalseTableQuestion.vue'
import ChoiceTableQuestion from '../components/questions/ChoiceTableQuestion.vue'
import { renderMarkdown } from '../utils/markdown'

const route = useRoute()
const router = useRouter()
const attempt = ref(null)
const loadError = ref('')


function execution(qid) { return attempt.value?.executions?.find(e => e.question_id === qid) }
function executionId(qid) { return execution(qid)?.execution_id }
function answer(qid) { return attempt.value?.answers?.find(a => a.question_id === qid) }
function markdownInline(source) { return renderMarkdown(source, { inline: true }) }
function formatScore(value) { return Number.isInteger(value) ? value : Number(value).toFixed(2) }

const live = createLiveRefresh({
  subscribeFirst: true,
  socket: io({ path: '/socket.io', transports:['websocket'], autoConnect: false }),
  room: `attempt_${route.params.id}`,
  fetchSnapshot: async () => (await api.myAttemptResults(route.params.id)).data,
  applySnapshot: data => { attempt.value = data },
  shouldPoll: joined => !joined && !attempt.value?.is_checked, pollOnError: false,
  onError: error => {
    if (error?.response?.status === 422) {
      live.stop()
      router.replace(`/attempt/${route.params.id}`)
      return
    }
    loadError.value = error ? 'Не удалось обновить результаты. Проверьте соединение и повторите.' : ''
  },
})
const loadResult = () => live.refresh()
onMounted(() => live.start())
onUnmounted(() => live.stop())

</script>
