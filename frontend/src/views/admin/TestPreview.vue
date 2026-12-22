<template>
  <div v-if="test && currentVariant" class="ge-fade-in">
    <div class="ge-page-header">
      <h4>{{ test.title }}<span v-if="currentVariant.title">: {{ currentVariant.title }}</span></h4>
      <div class="d-flex align-items-center gap-3 flex-wrap justify-content-end">
        <select v-if="test.variants.length > 1" :disabled="uploading" v-model.number="activeVariant" class="form-select form-select-sm ge-preview-variant-select">
          <option v-for="(variant, i) in test.variants" :key="variant.id" :value="i">
            {{ variant.title || `Вариант ${i + 1}` }}
          </option>
        </select>
        <span v-if="test.time_limit" class="ge-timer"><AppIcon name="clock" />{{ formatTime(test.time_limit * 60) }}</span>
        <button class="btn btn-danger btn-sm" disabled><AppIcon name="finish" />Завершить</button>
        <RouterLink :to="`/admin/tests/${test.id}`" class="btn btn-outline-secondary btn-sm"><AppIcon name="arrow-left" />К тесту</RouterLink>
      </div>
    </div>

    <p class="small text-muted">
      <span v-if="test.practice_mode" class="badge text-bg-primary me-2">Тренировочный режим</span>
      Пробные проверки доступны преподавателю и не входят в результаты учеников.
    </p>
    <div class="ge-progress">
      <div class="ge-progress-bar" :style="{ width: progressPct + '%' }" />
    </div>

    <div class="ge-question-tabs">
      <button v-if="hasInstructions" type="button" class="ge-tab ge-tab-label" :class="{ active: activeTab === -1 }"
        :disabled="uploading" :aria-current="activeTab === -1 ? 'step' : undefined" @click="activeTab = -1">Пояснение</button>
      <button type="button"
        v-for="(q, i) in currentVariant.questions"
        :key="q.id"
        :disabled="uploading" class="ge-tab"
        :class="[activeTab === i ? 'active' : '', isQuestionAnswered(q, answers[q.id]) ? 'answered' : '']"
        @click="activeTab = i"
      >
        {{ i + 1 }}
      </button>
    </div>

    <TestInstructions v-if="hasInstructions && activeTab === -1" :source="test.instructions" :disabled="uploading" @continue="activeTab = 0" />

    <div v-if="currentQuestion" class="card mb-3">
      <div class="card-header d-flex justify-content-between align-items-center">
        <span>{{ currentQuestion.title }}</span>
        <span class="badge bg-secondary">{{ currentQuestion.max_points }} б.</span>
      </div>
      <div class="card-body">
        <QuestionLayout :split="currentQuestion.type === 'code_input' && currentQuestion.ui_config?.layout === 'split'">
        <template #condition><MarkdownBody class="mb-3" :source="currentQuestion.body" :copy-code="currentQuestion.type === 'code_input'" /></template>
        <component
          :is="usesSubmission(currentQuestion) ? SubmissionAnswer : questionComponent(currentQuestion.type)" :key="currentQuestion.id"
          :question="previewQuestion" :preview="true"
          :modelValue="answers[currentQuestion.id]"
          :readonly="false"
          :checkResult="null"
          @update:modelValue="onAnswerUpdate" @uploading="uploading = $event"
        />
        </QuestionLayout>
        <p v-if="currentQuestion.check_type === 'manual'" class="small text-muted mt-3">Это задание проверяется вручную.</p>
        <div v-if="checkErrors[currentQuestion.id]" class="alert alert-danger mt-3" role="alert">{{ checkErrors[currentQuestion.id] }}</div>
        <ExecutionResult v-if="currentQuestion.check_type !== 'manual'" :key="currentQuestion.id"
          :execution-id="executions[currentQuestion.id]" :max-points="currentQuestion.max_points"
          :request-pending="!!submitting[currentQuestion.id]" @updated="onPreviewFinished">
          <template #actions>
            <IntermediateCheckButton :question="{ ...currentQuestion, allow_intermediate_check: true }"
              :readonly="uploading" :busy="!!checking[currentQuestion.id]" @check="onPreviewCheck" />
          </template>
          <template #secondary-actions>
            <ResetTemplateButton v-if="currentQuestion.type === 'code_input'" :question="currentQuestion"
              :readonly="uploading" :model-value="answers[currentQuestion.id]" @update:modelValue="onAnswerUpdate" />
          </template>
        </ExecutionResult>
        <div class="d-flex justify-content-between mt-3">
          <button class="btn btn-outline-secondary btn-sm" :disabled="uploading || (activeTab === 0 && !hasInstructions)" @click="activeTab--"><AppIcon name="arrow-left" />Назад</button>
          <button class="btn btn-outline-secondary btn-sm" :disabled="uploading || activeTab === currentVariant.questions.length - 1" @click="activeTab++">Далее<AppIcon name="arrow-right" class="ge-icon-trailing" /></button>
        </div>
      </div>
    </div>
  </div>
  <div v-else-if="loadError" class="alert alert-danger" role="alert">
    {{ loadError }} <button type="button" class="btn btn-sm btn-outline-danger ms-2" @click="loadTest">Повторить</button>
  </div>
  <div v-else class="text-center py-5"><div class="spinner-border" role="status" aria-label="Загрузка работы" /></div>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import api from '../../api'
import { isQuestionAnswered } from '../../utils/answers'
import { codeDraftForCheck } from '../../utils/submissionDraft'
import ExecutionResult from '../../components/ExecutionResult.vue'
import MarkdownBody from '../../components/MarkdownBody.vue'
import TestInstructions from '../../components/TestInstructions.vue'
import SubmissionAnswer from '../../components/SubmissionAnswer.vue'
import QuestionLayout from '../../components/QuestionLayout.vue'
import IntermediateCheckButton from '../../components/IntermediateCheckButton.vue'
import ResetTemplateButton from '../../components/ResetTemplateButton.vue'
import TextInputQuestion from '../../components/questions/TextInputQuestion.vue'
import CodeInputQuestion from '../../components/questions/CodeInputQuestion.vue'
import TrueFalseTableQuestion from '../../components/questions/TrueFalseTableQuestion.vue'
import InteractiveQuestion from '../../components/questions/InteractiveQuestion.vue'
import MultiInputQuestion from '../../components/questions/MultiInputQuestion.vue'
import MatrixInputQuestion from '../../components/questions/MatrixInputQuestion.vue'
import ChoiceTableQuestion from '../../components/questions/ChoiceTableQuestion.vue'

const questionComponents = {
  text_input: TextInputQuestion,
  code_input: CodeInputQuestion,
  true_false_table: TrueFalseTableQuestion,
  interactive: InteractiveQuestion,
  multi_input: MultiInputQuestion,
  matrix_input: MatrixInputQuestion, choice_table: ChoiceTableQuestion,
}

const route = useRoute()
const test = ref(null)
const loadError = ref('')
const activeVariant = ref(0)
const activeTab = ref(0)
const answers = reactive({})
const executions = reactive({}), checking = reactive({}), submitting = reactive({}), checkErrors = reactive({})
const uploading = ref(false)

const hasInstructions = computed(() => Boolean(test.value?.instructions?.trim()))
const currentVariant = computed(() => test.value?.variants?.[activeVariant.value] || null)
const currentQuestion = computed(() => currentVariant.value?.questions?.[activeTab.value] || null)
const usesSubmission=q=>!!q && ['ai','docker','tests_then_ai','manual'].includes(q.check_type)
const previewQuestion=computed(()=>{
  const q=currentQuestion.value
  if(!usesSubmission(q))return q
  const config=q.submission_config || q.check_config || {},lang=config.lang || (['docker','tests_then_ai'].includes(q.check_type)?'python':'text')
  return {...q,files_url:`/api/preview/questions/${q.id}/files`,submission_config:{...config,lang,allowed_languages:config.allowed_languages || [lang],submission_modes:config.submission_modes || (q.type==='code_input'?['files','code','project','repository']:['text','files'])}}
})
const progressPct = computed(() => {
  const questions = currentVariant.value?.questions || []
  if (!questions.length) return 0
  const answered = questions.filter(q => isQuestionAnswered(q, answers[q.id])).length
  return Math.round((answered / questions.length) * 100)
})

watch(activeVariant, () => { activeTab.value = hasInstructions.value ? -1 : 0 })

async function loadTest() {
  loadError.value = ''
  try {
    const { data } = await api.getTestPreview(route.params.id)
    test.value = data
    activeTab.value = hasInstructions.value ? -1 : 0
  } catch (error) {
    loadError.value = error.response?.data?.error || 'Не удалось загрузить работу. Повторите попытку.'
  }
}
onMounted(loadTest)

function questionComponent(type) {
  return questionComponents[type] || TextInputQuestion
}

function onAnswerUpdate(value) {
  if (!currentQuestion.value) return
  answers[currentQuestion.value.id] = value
}

function onPreviewFinished(run) {
  const id = Object.keys(executions).find(id => executions[id] === run.execution_id)
  if (id) checking[id] = false
}

async function onPreviewCheck() {
  const question = previewQuestion.value
  if (!question || checking[question.id] || uploading.value) return
  const id = question.id
  checking[id] = true; submitting[id] = true; checkErrors[id] = ''
  try {
    const draft = codeDraftForCheck(question, answers[id])
    if (draft) answers[id] = draft
    const { data } = await api.previewCheck(id, answers[id] ?? null)
    executions[id] = data.execution_id
  } catch (error) {
    checking[id] = false
    checkErrors[id] = error.response?.data?.error || 'Не удалось запустить пробную проверку. Повторите попытку.'
  } finally { submitting[id] = false }
}


function formatTime(s) {
  return `${Math.floor(s / 60)}:${(s % 60).toString().padStart(2, '0')}`
}
</script>
