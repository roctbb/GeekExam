<template>
  <div>
    <div v-if="error" class="alert alert-danger" role="alert">{{ error }}</div>
    <button v-if="readonly && (question.files_url || missingNames) && !filesLoaded" type="button" class="btn btn-sm btn-outline-secondary mb-2"
      :disabled="filesLoading" @click="loadFiles">{{ filesLoading ? 'Загрузка…' : question.files_url ? 'Материалы задания' : 'Показать имена файлов' }}</button>
    <p v-if="readonly && question.files_url && filesLoaded && !materials.length" class="small text-muted">Дополнительных материалов нет.</p>
    <div v-if="materials.length" class="mb-3"><strong class="small">Материалы задания</strong>
      <div v-for="file in materials" :key="file.id"><AttemptDownload :url="file.download_url" :filename="file.path">{{ file.path }}</AttemptDownload><span class="text-muted small" v-if="file.read_only"> · только чтение</span></div>
    </div>
    <fieldset :disabled="readonly || uploading">
      <div v-if="canChooseMode || languages.length > 1" class="row g-2 mb-3">
        <label v-if="canChooseMode" class="col-md-7">Способ сдачи<select class="form-select mt-1" :value="mode" @change="setMode($event.target.value)"><option v-for="key in allowedModes" :key="key" :value="key">{{ labels[key] }}</option></select></label>
        <label v-if="languages.length > 1" class="col-md-5">Язык<select class="form-select mt-1" :value="language" @change="patch({lang:$event.target.value})"><option v-for="lang in languages" :key="lang">{{ lang }}</option></select></label>
      </div>
      <template v-if="mode === 'repository'">
        <label class="d-block mb-2">Публичный репозиторий GitHub<input class="form-control mt-1" type="url" :value="value.repository_url || ''" @input="patch({repository_url:$event.target.value})" placeholder="https://github.com/username/project" /></label>
        <label class="d-block mb-3">Ветка, тег или коммит<input class="form-control mt-1" :value="value.repository_ref || ''" @input="patch({repository_ref:$event.target.value})" /></label>
        <p class="form-text">Сохранится конкретный коммит вместе с файлами решения.</p>
      </template>
      <template v-else>
        <label v-if="mode === 'text' || mode === 'files'" class="d-block mb-3">{{ mode === 'text' ? 'Ваш ответ' : 'Пояснение к работе' }}
          <textarea class="form-control mt-1" :rows="mode === 'text' ? 6 : 3" :value="value.text || ''" @input="patch({text:$event.target.value})" />
        </label>
        <pre v-if="mode === 'code' && readonly" class="ge-code mt-1">{{ value.code || '—' }}</pre>
        <CodeEditor v-else-if="mode === 'code'" :readonly="readonly" :model-value="value.code ?? question.ui_config?.starter_code ?? ''" :language="language" label="Код решения" @update:model-value="patch({code:$event,lang:language,mode:'code'})" />
        <div v-if="mode === 'project'">
          <div v-for="(file,index) in editorFiles" :key="index" class="mb-3">
            <div class="d-flex gap-2 mb-2"><input class="form-control" aria-label="Путь файла" :value="file.path" @input="editFile(index,{path:$event.target.value})" /><IconAction v-if="!readonly" icon="delete" :label="file.path ? `Убрать файл ${file.path}` : 'Убрать файл'" tone="danger" @click="removeEditor(index)" /></div>
            <pre v-if="readonly" class="ge-code">{{ file.content }}</pre>
            <CodeEditor v-else :model-value="file.content" :language="language" :label="file.path || 'Файл кода'" @update:model-value="editFile(index,{content:$event})" />
          </div>
          <button v-if="!readonly" type="button" class="btn btn-outline-secondary btn-sm" @click="addEditor">Добавить файл кода</button>
        </div>
        <div v-if="['files','project','text'].includes(mode)" class="mt-3">
          <label v-if="!readonly" class="d-block">Добавить файлы<input class="form-control mt-1" type="file" multiple :accept="config.allowed_extensions?.map(ext=>'.'+ext).join(',')" @change="upload" /></label>
          <p v-if="!readonly" class="form-text">До {{ config.max_files || 100 }} файлов, суммарно до {{ Math.round((config.max_total_bytes || 52428800)/1048576) }} МБ. ZIP, код, Excel и изображения — в зависимости от задания.</p>
          <ul class="list-unstyled mb-0"><li v-for="file in selectedFiles" :key="file.upload_id" class="d-flex gap-2 align-items-center flex-wrap my-2">
            <AttemptDownload :url="preview ? `/api/preview/files/${file.upload_id}` : `/api/answers/${answerId}/files/${file.upload_id}`" :filename="file.path || uploads[file.upload_id]?.path">{{ file.path || uploads[file.upload_id]?.path || 'Файл решения' }}</AttemptDownload>
            <IconAction v-if="!readonly" icon="close" :label="file.path ? `Убрать файл ${file.path}` : 'Убрать файл'" @click="removeUpload(file.upload_id)" />
          </li></ul>
        </div>
      </template>
    </fieldset>
    <div v-if="uploading" role="status" class="small text-muted mt-2">Загружаем файлы… Дождитесь завершения перед отправкой.</div>
    <p v-if="preview" class="form-text">Пробная проверка преподавателя. Файлы и ответы не входят в результаты учеников.</p>
    <CheckResult v-if="checkResult" :result="checkResult" :max-points="question.max_points" />
  </div>
</template>
<script setup>
import {computed,onMounted,onBeforeUnmount,ref} from 'vue'
import api from '../api'
import AttemptDownload from './AttemptDownload.vue'
import { defineAsyncComponent } from 'vue'
const CodeEditor = defineAsyncComponent(() => import('./CodeEditor.vue'))
import CheckResult from './CheckResult.vue'
import {allowedSubmissionModes,submissionMode} from '../utils/submissionDraft'
const props=defineProps({question:Object,modelValue:Object,answerId:Number,readonly:Boolean,checkResult:Object,preview:Boolean})
const emit=defineEmits(['update:modelValue','uploading'])
const value=computed(()=>props.modelValue || {})
const config=computed(()=>props.question.submission_config || props.question.check_config || {})
const labels={files:'Загрузить файлы',code:'Вставить код',text:'Ответ текстом',project:'Несколько файлов кода',repository:'GitHub-репозиторий'}
const allowedModes = computed(() => allowedSubmissionModes(props.question))
const canChooseMode = computed(() => allowedModes.value.length > 1)
const mode = computed(() => submissionMode(props.question,value.value,props.readonly))
const language=computed(()=>value.value.lang || config.value.lang || props.question.ui_config?.lang || (props.question.type==='code_input'?'python':'text'))
const languages=computed(()=>config.value.allowed_languages || [language.value])
const editorFiles=computed(()=>(value.value.files || []).filter(file=>typeof file.content==='string'))
const selectedFiles=computed(()=>(value.value.files || []).filter(file=>file.upload_id))
const uploading=ref(false),error=ref(''),uploads=ref({}),materials=ref([])
let disposed=false
function patch(fields){emit('update:modelValue',{...value.value,mode:mode.value,lang:language.value,...fields})}
function setMode(next){const base={mode:next,lang:language.value,text:value.value.text || ''};if(next==='code')base.code=value.value.code || '';if(next==='project')base.files=value.value.files || [{path:config.value.entrypoint || 'main.py',content:value.value.code || ''}];if(['files','text'].includes(next))base.files=value.value.files || [];if(next==='repository'){base.repository_url=value.value.repository_url || '';base.repository_ref=value.value.repository_ref || ''}emit('update:modelValue',base)}
function editFile(index,fields){patch({files:[...editorFiles.value.map((file,i)=>i===index?{...file,...fields}:file),...selectedFiles.value]})}
function removeEditor(index){patch({files:[...editorFiles.value.filter((_,i)=>i!==index),...selectedFiles.value]})}
function removeUpload(id){patch({files:(value.value.files || []).filter(file=>file.upload_id!==id)})}
function addEditor(){patch({files:[...(value.value.files || []),{path:`file${editorFiles.value.length+1}.${language.value==='cpp'?'cpp':'py'}`,content:''}]})}
async function upload(event){
  const files=[...event.target.files];event.target.value='';if(!files.length || uploading.value)return
  if(files.some(file=>file.size>(config.value.max_file_bytes || 52428800))){error.value='Файл превышает допустимый размер';return}
  uploading.value=true;emit('uploading',true);error.value=''
  const added=[]
  try{
    for(const file of files){const {data}=await (props.preview ? api.uploadPreviewFile(file) : api.uploadAnswerFile(props.answerId,file));added.push({upload_id:data.id,path:data.path});uploads.value[data.id]=data}
  }catch(e){error.value=e.response?.data?.error || 'Не удалось загрузить часть файлов. Уже загруженные добавлены в ответ.'}
  finally{
    uploading.value=false;emit('uploading',false)
    if(!disposed && added.length){const names=new Set(added.map(file=>file.path));patch({files:[...(value.value.files || []).filter(file=>!names.has(file.path)),...added]})}
  }
}
const missingNames = computed(() => selectedFiles.value.some(file => !file.path))
const filesLoaded=ref(false), filesLoading=ref(false)
async function loadFiles() {
  if (filesLoading.value || filesLoaded.value) return
  filesLoading.value = true
  error.value = ''
  try {
    const [names, task] = await Promise.all([
      missingNames.value && (props.answerId || props.preview) ? (props.preview ? api.previewFiles() : api.answerFiles(props.answerId)) : null,
      props.question.files_url ? api.taskFiles(props.question.files_url) : null,
    ])
    if (disposed) return
    if (names) uploads.value = Object.fromEntries(names.data.items.map(file => [file.id, file]))
    materials.value = task?.data.items || []
    filesLoaded.value = true
  } catch {
    if (!disposed) error.value = 'Не удалось загрузить список материалов и файлов. Обновите страницу.'
  } finally { filesLoading.value = false }
}
onMounted(() => { if (!props.readonly) loadFiles() })
onBeforeUnmount(()=>{disposed=true;emit('uploading',false)})
</script>
