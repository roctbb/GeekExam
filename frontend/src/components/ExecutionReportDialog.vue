<template>
  <dialog ref="dialog" class="execution-dialog" :aria-labelledby="titleId" @cancel.prevent="$emit('close')" @click="backdrop">
    <header>
      <div><h5 :id="titleId">{{ number ? `Проверка №${number}` : initialTab === 'public' ? 'Публичные тесты' : 'Отчёт о проверке' }}</h5><p v-if="run?.created_at">{{ new Date(run.created_at).toLocaleString('ru-RU') }}</p></div>
      <button type="button" class="report-close" aria-label="Закрыть отчёт" title="Закрыть отчёт" @click="$emit('close')"><AppIcon name="close" /></button>
    </header>
    <div class="report-body">
      <ExecutionProgress v-if="activeProgress" :progress="activeProgress" />
      <nav class="report-tabs" aria-label="Раздел отчёта">
        <button type="button" :aria-pressed="tab==='public'" @click="tab='public'">Публичные тесты <span>{{ visibleTests.length }}</span></button>
        <button type="button" :aria-pressed="tab==='report'" @click="tab='report'">Полный отчёт</button>
      </nav>
      <p v-if="loading" class="report-empty" role="status">Загрузка…</p>
      <p v-if="error" class="text-danger" role="alert">{{ error }}</p>
      <section v-if="tab==='public'" aria-label="Публичные тесты">
        <p v-if="!loading && !visibleTests.length" class="report-empty">Публичные тесты не заданы.</p>
        <article v-for="test in visibleTests" :key="test.number" class="public-test">
          <div class="test-heading"><strong>Тест №{{ test.number }}</strong><span class="verdict" :class="tone(test.verdict)">{{ verdicts[test.verdict] || 'Не запускалось' }}</span></div>
          <ExecutionTestFields :test="test" />
        </article>
      </section>
      <section v-else aria-label="Полный отчёт">
        <p v-if="!run && !loading" class="report-empty">Запустите проверку, чтобы увидеть отчёт по решению.</p>
        <template v-if="run">
          <div v-if="run.report?.tests?.length">
            <div class="report-summary"><strong>{{ run.report.passed }} из {{ run.report.total }} тестов пройдено</strong></div>
            <div v-if="run.report.groups?.length" class="report-groups"><span v-for="group in run.report.groups" :key="group.id">{{ group.name }} <strong>{{ group.passed }}/{{ group.total }}</strong></span></div>
            <details v-for="test in run.report.tests" :key="test.number" class="report-test" :open="test.verdict==='compilation_error' || (test.is_public && failedVerdict(test.verdict))">
              <summary><strong>Тест №{{ test.number }}</strong><span class="verdict" :class="tone(test.verdict)">{{ verdicts[test.verdict] || 'Ошибка проверки' }}</span><span class="test-visibility">{{ test.is_public ? 'Публичный' : 'Скрытый' }}</span></summary>
              <ExecutionTestFields :test="test" />
            </details>
          </div>
          <p v-else-if="!run.criteria?.length && !run.comment" class="report-empty">Отчёт появится после выполнения проверки.</p>
          <pre v-if="run.comment && !run.criteria?.length && !run.report?.tests?.length" class="ge-code mt-3">{{ run.comment }}</pre>
          <div v-if="run.criteria?.length" class="report-criteria">
            <h6>Критерии</h6>
            <div v-for="(criterion,i) in run.criteria" :key="i"><div class="test-heading"><strong>{{ criterion.title }}</strong><span>{{ criterion.points }} / {{ criterion.maximum }}</span></div><p>{{ criterion.comment }}</p></div>
          </div>
          <details v-if="run.comment && run.criteria?.length" class="report-comment"><summary>Общий комментарий</summary><div class="ge-answer-text mt-2">{{ run.comment }}</div></details>
          <details v-if="showSource" class="report-source"><summary>Отправленная версия решения</summary>
            <pre v-if="run.answer?.text" class="ge-code mt-2">{{ run.answer.text }}</pre>
            <p v-if="run.repository?.commit" class="small">Коммит {{ run.repository.commit }}</p>
            <AttemptDownload v-if="run.repository?.archive?.download_url" :url="run.repository.archive.download_url">Скачать репозиторий</AttemptDownload>
            <details v-for="file in run.files || []" :key="file.path" class="mt-2"><summary>{{ file.path }}</summary>
              <pre v-if="file.artifact.type==='inline'" class="ge-code mt-2">{{ file.artifact.text }}</pre>
              <AttemptDownload v-else :url="file.artifact.download_url" :filename="file.path">Скачать оригинал · {{ file.bytes }} байт</AttemptDownload>
            </details>
          </details>
        </template>
      </section>
    </div>
  </dialog>
</template>
<script setup>
import {computed,onMounted,onUnmounted,ref,watch} from 'vue'
import AttemptDownload from './AttemptDownload.vue'
import ExecutionTestFields from './ExecutionTestFields.vue'
import ExecutionProgress from './ExecutionProgress.vue'
import {executionIsActive} from '../utils/executionPresentation'
const props=defineProps({run:Object,progress:Object,loading:Boolean,error:String,number:Number,showSource:Boolean,publicTests:{type:Array,default:()=>[]},initialTab:{type:String,default:'public'}})
const emit=defineEmits(['close']),dialog=ref(null),tab=ref(props.initialTab)
const activeProgress=computed(()=>{
  const value=props.run && (props.progress || props.run.progress || {phase:props.run.state})
  return executionIsActive(value)?value:null
})
watch(()=>props.initialTab,value=>{tab.value=value})
const titleId=`execution-report-${Math.random().toString(36).slice(2)}`
const verdicts={passed:'Пройден',wrong_answer:'Неверный ответ',skipped:'Не запускалось',compilation_error:'Ошибка компиляции',runtime_error:'Ошибка выполнения',time_limit_exceeded:'Превышено время',output_limit_exceeded:'Превышен вывод',error:'Ошибка проверки'}
const failedVerdict=verdict=>['wrong_answer','runtime_error','time_limit_exceeded','output_limit_exceeded','compilation_error','error'].includes(verdict)
const tone=verdict=>verdict==='passed'?'verdict-pass':failedVerdict(verdict)?'verdict-fail':'verdict-idle'
const visibleTests=computed(()=>{
  const results=props.run?.report?.tests || []
  const fixtures=props.run?.public_tests?.length?props.run.public_tests:props.publicTests.length?props.publicTests:results.filter(test=>test.is_public)
  return fixtures.map(test=>({...test,...results.find(row=>row.number===test.number)}))
})
let previousFocus
onMounted(()=>{previousFocus=document.activeElement;dialog.value.showModal()})
onUnmounted(()=>{if(previousFocus?.isConnected)previousFocus.focus()})
function backdrop(event){if(event.target!==dialog.value)return;const rect=dialog.value.getBoundingClientRect();if(event.clientX<rect.left||event.clientX>rect.right||event.clientY<rect.top||event.clientY>rect.bottom)emit('close')}
</script>
<style scoped>
.report-close { display: grid; place-items: center; flex: 0 0 36px; width: 36px; height: 36px; padding: 0; border: 0; border-radius: 6px; background: transparent; color: var(--ge-secondary-text); cursor: pointer; }
.report-close :deep(.ge-icon) { width: 18px; height: 18px; margin: 0; }
.report-close:hover { background: var(--ge-surface-subtle); color: var(--ge-text); }
.report-close:focus-visible { outline: 2px solid var(--ge-primary); outline-offset: 2px; }
.report-comment { margin-top: 16px; font-size: 13px; }
@media (pointer: coarse) { .report-close { flex-basis: 44px; width: 44px; height: 44px; } }
.execution-dialog{padding:0;margin:auto;width:min(960px,calc(100vw - 24px));max-height:90dvh;border:1px solid var(--bs-border-color);border-radius:8px;background:var(--bs-body-bg);color:var(--bs-body-color)}.execution-dialog::backdrop{background:#0008}.execution-dialog>header{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;padding:18px 22px 14px;border-bottom:1px solid var(--bs-border-color);position:sticky;top:0;background:var(--bs-body-bg);z-index:1}header h5{font-size:18px;margin:0}header p{font-size:12px;color:var(--bs-secondary-color);margin:5px 0 0}.report-body{padding:6px 22px 20px}.report-tabs{display:flex;gap:20px;border-bottom:1px solid var(--bs-border-color);margin:4px 0 16px}.report-tabs button{border:0;border-bottom:2px solid transparent;background:none;padding:12px 0;color:var(--bs-secondary-color);font-size:13px;font-weight:500;white-space:nowrap}.report-tabs button[aria-pressed=true]{color:var(--bs-primary);border-bottom-color:var(--bs-primary)}.report-tabs button span{font-size:11px;background:var(--bs-tertiary-bg);border-radius:4px;margin-left:4px;padding:2px 5px}.report-empty{font-size:13px;color:var(--bs-secondary-color);padding:16px 0;margin:0}.public-test{border:1px solid var(--bs-border-color);border-radius:6px;padding:12px 14px;margin-bottom:12px}.test-heading{display:flex;justify-content:space-between;align-items:center;gap:12px;font-size:13px}.test-heading strong{font-weight:500}.verdict{font-size:12px;white-space:nowrap}.verdict-pass{color:var(--bs-success)}.verdict-fail{color:var(--bs-danger)}.verdict-idle,.test-visibility{color:var(--bs-secondary-color)}.report-summary{font-size:13px;margin:0 0 14px}.report-groups{display:flex;flex-wrap:wrap;gap:8px 18px;font-size:12px;color:var(--bs-secondary-color);margin-bottom:14px}.report-test{border-top:1px solid var(--bs-border-color);padding:11px 0}.report-test summary{display:flex;align-items:center;gap:12px;cursor:pointer;font-size:13px}.report-test summary strong{font-weight:500;min-width:65px}.test-visibility{margin-left:auto;font-size:11px}.report-criteria{margin-top:22px}.report-criteria>div{border-top:1px solid var(--bs-border-color);padding:12px 0}.report-criteria p{white-space:pre-wrap;font-size:13px;margin:6px 0 0;color:var(--bs-secondary-color)}.report-source{border-top:1px solid var(--bs-border-color);padding-top:14px;margin-top:20px;font-size:13px}.ge-code{white-space:pre-wrap;overflow-wrap:anywhere;max-height:24rem;overflow:auto;background:var(--bs-tertiary-bg);border-radius:4px;padding:10px;font-size:13px}summary{cursor:pointer;overflow-wrap:anywhere}@media(max-width:480px){.execution-dialog>header{padding:14px}.report-body{padding:4px 14px 14px}.report-tabs{gap:16px}.public-test{padding:10px}.report-test summary{gap:6px}}
</style>
