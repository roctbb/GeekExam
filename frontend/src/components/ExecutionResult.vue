<template>
  <section v-if="$slots.actions || executionId || run || error || publicTestsUrl || presentation.progress || presentation.showResult" class="execution-result">
      <div v-if="$slots.actions || executionId || run || publicTestsUrl" class="execution-actions">
        <slot name="actions" />
        <button v-if="run || executionId" type="button" class="btn btn-sm btn-outline-secondary" @click="openReport(run?.execution_id || executionId)">{{ initialState === 'error' ? 'Ошибка проверки · Отчёт' : 'Отчёт' }}</button>
        <button v-if="publicTestsUrl" type="button" class="btn btn-sm btn-outline-secondary" @click="openReport('public-tests','public')">Публичные тесты</button>
        <button v-if="answerId && (executionId || run)" type="button" class="btn btn-sm btn-outline-secondary" :aria-expanded="historyOpen" @click="toggleHistory">История проверок</button>
        <slot name="secondary-actions" />
      </div>
      <p v-if="$slots.hint" class="execution-hint"><slot name="hint" /></p>
      <div v-if="error" class="alert alert-warning mt-2" role="status">{{ error }} <button type="button" class="btn btn-sm btn-outline-secondary" @click="load">Обновить</button></div>
      <div v-if="presentation.progress || (presentation.showResult && displayResult) || historyOpen" class="execution-feedback">
      <div v-if="presentation.progress || (presentation.showResult && displayResult)" class="execution-status">
        <ExecutionProgress v-if="presentation.progress" :progress="presentation.progress" />
        <CheckResult v-else :result="displayResult" :max-points="maxPoints" :compact="!!run && !run.check_result" />
      </div>
      <span v-if="historyOpen && historyLoading" class="small text-muted">Загружаем историю…</span>
      <nav v-if="historyOpen && pipeline.length" class="execution-pipeline" aria-label="История проверок">
        <span class="pipeline-label">Запуски</span>
        <ol><li v-for="(item,index) in pipeline" :key="item.execution_id">
          <button type="button" :class="`pipeline-${outcome(item)}`" :aria-current="item.execution_id===(selectedId || run?.execution_id)?'true':undefined"
            :aria-label="`Проверка №${item.number || index+1}: ${outcomeLabel(item)}`" :title="`${outcomeLabel(item)}${item.created_at?' · '+new Date(item.created_at).toLocaleString('ru-RU'):''}`"
            @click="openReport(item.execution_id,'report')">
            <AppIcon :name="outcome(item)==='passed'?'circle-check':outcome(item)==='partial'?'circle-half-stroke':['error','failed'].includes(outcome(item))?'circle-xmark':outcome(item)==='running'?'play':'clock'" />
            <span>{{ item.number || index+1 }}</span>
          </button>
        </li></ol>
        <button v-if="hasMore" type="button" class="btn btn-sm btn-outline-secondary" :disabled="historyLoading" @click="fetchHistory(false)">Ещё</button>
      </nav>
      </div>
      <p v-if="historyOpen && historyError" class="small text-danger mb-0">{{ historyError }} <button type="button" class="btn btn-link btn-sm" @click="fetchHistory(true)">Повторить</button></p>
    <ExecutionReportDialog v-if="selectedId" :key="selectedId" :run="viewedRun" :progress="viewedProgress" :loading="reportLoading" :error="reportError"
      :number="history.find(item=>item.execution_id===selectedId)?.number" :public-tests="publicFixtures" :initial-tab="reportTab" :show-source="showSource" @close="closeReport" />
  </section>
</template>
<script setup>
import {computed,onBeforeUnmount,ref,watch} from 'vue'
import api from '../api'
import ExecutionReportDialog from './ExecutionReportDialog.vue'
import ExecutionProgress from './ExecutionProgress.vue'
import CheckResult from './CheckResult.vue'
import {executionPresentation} from '../utils/executionPresentation'
import {subscribe} from '../utils/executionSocket'
import {createExecutionMonitor} from '../utils/executionMonitor'
const props=defineProps({answerId:Number,executionId:String,initialState:String,showSource:{type:Boolean,default:true},checkState:String,publicTestsUrl:String,result:Object,maxPoints:Number,requestPending:Boolean})
const emit=defineEmits(['updated'])
const run=ref(null),progress=ref(null),error=ref(''),history=ref([]),selectedId=ref(null)
const historyLoading=ref(false),historyError=ref(''),hasMore=ref(false)
const detail=ref(null),detailProgress=ref(null),reportLoading=ref(false),reportError=ref('')
const publicFixtures=ref([]),reportTab=ref('public')
const displayResult=computed(()=>props.result || run.value?.check_result)
const presentation=computed(()=>executionPresentation({run:run.value,progress:progress.value,result:displayResult.value,
  checkState:props.checkState,requestPending:props.requestPending,dialogOpen:!!selectedId.value}))
const historyOpen=ref(false)
const viewedRun=computed(()=>selectedId.value===run.value?.execution_id?run.value:detail.value)
const viewedProgress=computed(()=>selectedId.value===run.value?.execution_id?progress.value:detailProgress.value)
const pipeline=computed(()=>{
  const items=history.value.map(item=>item.execution_id===run.value?.execution_id?{...item,state:run.value.state,outcome:run.value.outcome}:item)
  if(run.value && !items.some(item=>item.execution_id===run.value.execution_id))items.unshift(run.value)
  return items.reverse()
})
const outcome=item=>item.outcome || (['queued','running','error'].includes(item.state)?item.state:'completed')
const outcomeLabel=item=>({queued:'В очереди',running:'Проверяется',passed:'Полный балл',partial:'Частичный балл',failed:'Не пройдено',error:'Ошибка проверки',completed:'Проверка завершена'}[outcome(item)])
let stop=()=>{},stopDetail=()=>{},generation=0,detailGeneration=0,historyGeneration=0,page=0,disposed=false
const completed=new Set()
function closeReport(){detailGeneration++;stopDetail();stopDetail=()=>{};selectedId.value=null;detail.value=null;reportError.value=''}
function toggleHistory(){
  historyOpen.value=!historyOpen.value
  if(historyOpen.value)fetchHistory()
}
async function fetchHistory(reset=true){
  if(!historyOpen.value || !props.answerId || (!reset && historyLoading.value))return
  const ticket=++historyGeneration,answerId=props.answerId,nextPage=reset?1:page+1
  historyLoading.value=true
  try{
    const {data}=await api.executionHistory(answerId,nextPage)
    if(disposed || ticket!==historyGeneration || props.answerId!==answerId)return
    history.value=reset?data.items:[...history.value,...data.items.filter(item=>!history.value.some(old=>old.execution_id===item.execution_id))]
    page=nextPage;hasMore.value=!!data.has_more;historyError.value=''
  }catch{if(!disposed && ticket===historyGeneration)historyError.value='Не удалось загрузить историю.'}
  finally{if(ticket===historyGeneration)historyLoading.value=false}
}
function load(){
  if(!props.executionId && props.checkState!=='checking')return
  const ticket=++generation,answerId=props.answerId,executionId=props.executionId
  stop()
  const active=()=>!disposed && ticket===generation
  const monitor=createExecutionMonitor({
    fetchSnapshot:async()=>(await (answerId ? api.execution(answerId) : api.executionRun(executionId))).data,subscribe,
    snapshot:data=>{if(active())run.value=data},
    progress:event=>{if(active())progress.value=event},
    error:failure=>{if(active())error.value=failure?'Связь с проверкой прервана. Автоматически обновляем статус…':''},
    terminal:data=>{if(active() && !completed.has(data.execution_id)){completed.add(data.execution_id);fetchHistory(true);emit('updated',data)}},
  })
  stop=()=>monitor.stop()
  monitor.start()
}
function openReport(id,tab='report'){
  closeReport();selectedId.value=id
  reportLoading.value=false;reportTab.value=tab;publicFixtures.value=[]
  if(id==='public-tests'){
    const ticket=++detailGeneration
    reportLoading.value=true
    api.publicTests(props.publicTestsUrl).then(({data})=>{if(!disposed && ticket===detailGeneration)publicFixtures.value=data.items})
      .catch(()=>{if(!disposed && ticket===detailGeneration)reportError.value='Не удалось загрузить публичные тесты.'})
      .finally(()=>{if(!disposed && ticket===detailGeneration)reportLoading.value=false})
    return
  }
  if(id===run.value?.execution_id)return
  const ticket=++detailGeneration
  reportLoading.value=true;detailProgress.value=null
  const active=()=>!disposed && ticket===detailGeneration
  const monitor=createExecutionMonitor({
    fetchSnapshot:async()=>(await api.executionRun(id)).data,subscribe,
    snapshot:data=>{if(active()){detail.value=data;reportLoading.value=false;reportError.value=''}},
    progress:event=>{if(active())detailProgress.value=event},
    error:failure=>{if(active() && failure){reportLoading.value=false;reportError.value='Не удалось открыть проверку. Повторяем загрузку…'}},
    terminal:()=>{if(active())fetchHistory(true)},
  })
  stopDetail=()=>monitor.stop();monitor.start()
}
watch(()=>[props.answerId,props.executionId],()=>{
  generation++;stop();closeReport();historyGeneration++;history.value=[];page=0;hasMore.value=false
  run.value=null;progress.value=null;error.value='';historyOpen.value=false
  // Completed submissions have a summary in the attempt. The report is fetched only on demand.
  if(!['completed','error'].includes(props.initialState))load()
},{immediate:true})
onBeforeUnmount(()=>{disposed=true;generation++;historyGeneration++;stop();closeReport()})
</script>
<style scoped>
.execution-result { min-width: 0; margin-top: 12px; }
.execution-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.execution-hint { margin: 8px 0 0; color: var(--ge-secondary-text); font-size: 12px; line-height: 1.6; }
.execution-feedback { margin-top: 12px; padding: 10px 12px 0; background: var(--ge-surface-subtle); border: 1px solid var(--ge-border); border-radius: 8px; }
.execution-status { padding: 0 0 10px; }
.execution-status :deep(.execution-progress) { padding: 0; }
.execution-status :deep(.ge-check) { font-size: 13px; }
.execution-pipeline { display: flex; align-items: baseline; gap: 12px; min-width: 0; }
.pipeline-label { flex: none; padding-top: 8px; font-size: 12px; color: var(--ge-secondary-text); }
.execution-pipeline ol { display: flex; align-items: center; min-width: 0; margin: 0; padding: 2px 2px 12px; overflow-x: auto; overflow-y: hidden; list-style: none; scrollbar-width: thin; }
.execution-pipeline li { display: flex; align-items: center; }
.execution-pipeline li + li::before { content: ''; width: 8px; height: 1px; background: var(--ge-control-border); flex: none; }
.execution-pipeline li button { display: flex; align-items: center; gap: 5px; min-height: 30px; padding: 4px 7px; border: 1px solid transparent; border-radius: 5px; background: var(--ge-surface); color: var(--ge-secondary-text); font-size: 12px; white-space: nowrap; }
.execution-pipeline li button[aria-current=true] { border-color: var(--ge-primary); background: var(--ge-primary-soft); }
.execution-pipeline li button:hover { border-color: var(--ge-control-border); }
.execution-pipeline li button:focus-visible { outline: 2px solid var(--ge-primary); outline-offset: -2px; }
.execution-pipeline li .pipeline-passed { color: var(--bs-success); }
.execution-pipeline li .pipeline-partial { color: var(--bs-warning-text-emphasis); }
.execution-pipeline li .pipeline-failed, .execution-pipeline li .pipeline-error { color: var(--bs-danger); }
.execution-pipeline li .pipeline-running, .execution-pipeline li .pipeline-queued { color: var(--ge-primary); }
@media (max-width: 480px) {
  .execution-feedback { padding-inline: 8px; }
  .execution-pipeline { gap: 8px; }
  .execution-hint { font-size: 11px; }
}
</style>
