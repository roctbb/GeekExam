<template>
  <section v-if="run || error || publicTestsUrl" class="execution-result mt-3 border-top pt-2">
    <div v-if="error" class="alert alert-warning" role="status">{{ error }} <button type="button" class="btn btn-sm btn-outline-secondary" @click="load">Обновить</button></div>
    <template v-if="run || publicTestsUrl">
      <div class="execution-toolbar">
        <ExecutionProgress v-if="run" :progress="progress || run.progress || {phase:run.state}" />
        <button type="button" class="btn btn-sm btn-outline-secondary" @click="openReport(run?.execution_id || 'public-tests',publicMode?'public':'report')">{{ publicMode ? 'Публичные тесты' : 'Отчёт' }}</button>
      </div>
      <nav v-if="pipeline.length" class="execution-pipeline" aria-label="История проверок">
        <span class="pipeline-label">Запуски</span>
        <ol><li v-for="(item,index) in pipeline" :key="item.execution_id">
          <button type="button" :class="`pipeline-${outcome(item)}`" :aria-current="item.execution_id===(selectedId || run?.execution_id)?'true':undefined"
            :aria-label="`Проверка №${item.number || index+1}: ${outcomeLabel(item)}`" :title="`${outcomeLabel(item)}${item.created_at?' · '+new Date(item.created_at).toLocaleString('ru-RU'):''}`"
            @click="openReport(item.execution_id,'report')">
            <span v-if="['queued','running'].includes(outcome(item))" class="spinner-border spinner-border-sm" aria-hidden="true" />
            <AppIcon v-else :name="outcome(item)==='passed'?'circle-check':outcome(item)==='partial'?'circle-half-stroke':['error','failed'].includes(outcome(item))?'circle-xmark':'clock'" />
            <span>{{ item.number || index+1 }}</span>
          </button>
        </li></ol>
        <button v-if="hasMore" type="button" class="btn btn-sm btn-outline-secondary" :disabled="historyLoading" @click="fetchHistory(false)">Ещё</button>
      </nav>
      <p v-if="historyError" class="small text-danger mb-0">{{ historyError }} <button type="button" class="btn btn-link btn-sm" @click="fetchHistory(true)">Повторить</button></p>
    </template>
    <ExecutionReportDialog v-if="selectedId" :key="selectedId" :run="viewedRun" :progress="viewedProgress" :loading="reportLoading" :error="reportError"
      :number="history.find(item=>item.execution_id===selectedId)?.number" :public-tests="publicFixtures" :initial-tab="reportTab" :show-source="showSource" @close="closeReport" />
  </section>
</template>
<script setup>
import {computed,onBeforeUnmount,ref,watch} from 'vue'
import api from '../api'
import ExecutionReportDialog from './ExecutionReportDialog.vue'
import ExecutionProgress from './ExecutionProgress.vue'
import {subscribe} from '../utils/executionSocket'
import {createExecutionMonitor} from '../utils/executionMonitor'
const props=defineProps({answerId:Number,executionId:String,showSource:{type:Boolean,default:true},checkState:String,publicTestsUrl:String})
const emit=defineEmits(['updated'])
const run=ref(null),progress=ref(null),error=ref(''),history=ref([]),selectedId=ref(null)
const historyLoading=ref(false),historyError=ref(''),hasMore=ref(false)
const detail=ref(null),detailProgress=ref(null),reportLoading=ref(false),reportError=ref('')
const publicFixtures=ref([]),reportTab=ref('public')
const publicMode=computed(()=>!!props.publicTestsUrl || Array.isArray(run.value?.public_tests) || !!run.value?.report?.tests?.length)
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
async function fetchHistory(reset=true){
  if(!props.answerId || (!reset && historyLoading.value))return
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
  if(!props.answerId)return
  const ticket=++generation,answerId=props.answerId
  stop()
  const active=()=>!disposed && ticket===generation
  const monitor=createExecutionMonitor({
    fetchSnapshot:async()=>(await api.execution(answerId)).data,subscribe,
    snapshot:data=>{if(active())run.value=data},
    progress:event=>{if(active())progress.value=event},
    error:failure=>{if(active())error.value=failure?'Связь с проверкой прервана. Автоматически обновляем статус…':''},
    terminal:data=>{if(active() && !completed.has(data.execution_id)){completed.add(data.execution_id);fetchHistory(true);emit('updated')}},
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
  closeReport();historyGeneration++;history.value=[];page=0;hasMore.value=false
  run.value=null;progress.value=null;error.value='';fetchHistory(true);load()
},{immediate:true})
onBeforeUnmount(()=>{disposed=true;generation++;historyGeneration++;stop();closeReport()})
</script>
<style scoped>
.execution-result{min-width:0}.execution-toolbar{display:flex;align-items:center;justify-content:flex-end;gap:16px;flex-wrap:wrap}.execution-toolbar>.execution-progress{flex:1;min-width:180px}.execution-toolbar>button{font-size:12px;white-space:nowrap}.execution-pipeline{border-top:1px solid var(--bs-border-color)}.execution-pipeline{display:flex;align-items:center;gap:12px;padding:8px 0;min-width:0}.pipeline-label{font-size:12px;color:var(--bs-secondary-color);flex:none}.execution-pipeline ol{display:flex;list-style:none;padding:0;margin:0;overflow:auto;align-items:center;min-width:0}.execution-pipeline li{display:flex;align-items:center}.execution-pipeline li+li:before{content:'';width:14px;height:1px;background:var(--bs-border-color);flex:none}.execution-pipeline li button{display:flex;align-items:center;gap:6px;border:1px solid var(--bs-border-color);background:var(--bs-body-bg);color:var(--bs-secondary-color);border-radius:4px;padding:5px 8px;min-height:32px;white-space:nowrap;font-size:12px}.execution-pipeline li button[aria-current=true]{outline:2px solid currentColor;outline-offset:-1px}.execution-pipeline li button:hover,.execution-pipeline li button:focus-visible{background:var(--bs-tertiary-bg)}.execution-pipeline li .pipeline-passed{color:var(--bs-success)}.execution-pipeline li .pipeline-partial{color:var(--bs-warning-text-emphasis)}.execution-pipeline li .pipeline-failed,.execution-pipeline li .pipeline-error{color:var(--bs-danger)}.execution-pipeline li .pipeline-running,.execution-pipeline li .pipeline-queued{color:var(--bs-primary)}.spinner-border-sm{width:12px;height:12px}
</style>
