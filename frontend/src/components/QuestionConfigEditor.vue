<template>
  <div>
    <p v-if="!valid" class="text-danger small" role="alert">Исправьте JSON в дополнительных настройках, чтобы пользоваться формой.</p>
    <fieldset :disabled="!valid" class="row g-3">
      <label v-if="type === 'text_input'" class="col-12 form-check ms-2">
        <input type="checkbox" class="form-check-input" :checked="ui.multiline" @change="set('ui', 'multiline', $event.target.checked)" />
        Многострочный ответ
      </label>
      <label v-if="type === 'text_input'" class="col-md-6">Подсказка в поле ответа
        <input class="form-control mt-1" :value="ui.placeholder || ''" @input="set('ui', 'placeholder', $event.target.value)" />
      </label>
      <template v-if="type === 'code_input'">
        <label class="col-md-6">Язык программирования
          <input class="form-control mt-1" :value="ui.lang || check.lang || 'python'" placeholder="python" @input="setLanguage($event.target.value)" />
        </label>
        <label class="col-md-6">Расположение задания и редактора
          <select class="form-select mt-1" :value="ui.layout || ''" @change="set('ui', 'layout', $event.target.value)">
            <option value="">Друг под другом</option><option value="split">Рядом</option>
          </select>
        </label>
        <label class="col-12">Начальный код
          <textarea class="form-control font-monospace mt-1" rows="5" :value="ui.starter_code || ''" @input="set('ui', 'starter_code', $event.target.value)" />
        </label>
      </template>
      <label v-if="checkType === 'exact' && type === 'text_input'" class="col-12">Правильный ответ
        <textarea class="form-control mt-1" rows="3" :value="check.answer ?? ''" @input="set('check', 'answer', $event.target.value)" />
      </label>
      <template v-if="['ai','tests_then_ai'].includes(checkType)">
        <label class="col-12">Приватные инструкции ИИ
          <textarea class="form-control mt-1" rows="4" :value="check.prompt ?? check.private_instructions ?? ''" @input="set('check', 'prompt', $event.target.value)" />
        </label>
        <label class="col-12">Эталонный ответ
          <textarea class="form-control mt-1" rows="4" :value="check.reference_answer ?? check.answer ?? ''" @input="set('check', 'reference_answer', $event.target.value)" />
        </label>
        <label class="col-12">Модель ИИ (необязательно)<input class="form-control mt-1" :value="check.gpt_model || ''" @input="set('check','gpt_model',$event.target.value || null)" /></label>
      </template>
      <template v-if="['ai','docker','tests_then_ai','manual'].includes(checkType)">
        <div class="col-12"><strong>Форматы сдачи</strong><p class="form-text">Ученик выбирает один из разрешённых способов. Файлы можно приложить к тексту или проекту.</p>
          <label v-for="(label,key) in availableModes" :key="key" class="form-check form-check-inline"><input class="form-check-input" type="checkbox" :checked="submissionModes.includes(key)" @change="toggleMode(key,$event.target.checked)" />{{ label }}</label>
        </div>
        <label class="col-md-6">Языки через запятую<input class="form-control mt-1" :value="(check.allowed_languages || [check.lang || ui.lang || (['docker','tests_then_ai'].includes(checkType) ? 'python':'text')]).join(', ')" @change="set('check','allowed_languages',$event.target.value.split(',').map(s=>s.trim()).filter(Boolean))" /></label>
        <label class="col-md-6">Точка входа<input class="form-control mt-1" :value="check.entrypoint || ''" placeholder="main.py" @input="set('check','entrypoint',$event.target.value)" /></label>
        <label class="col-md-6">Расширения файлов через запятую<input class="form-control mt-1" :value="(check.allowed_extensions || []).join(', ')" placeholder="py, cpp, zip, xlsx, png" @change="set('check','allowed_extensions',$event.target.value.split(',').map(s=>s.trim().replace(/^\./,'')).filter(Boolean))" /></label>
        <label class="col-md-3">Максимум файлов<input class="form-control mt-1" type="number" min="1" max="100" :value="check.max_files || 100" @change="set('check','max_files',Number($event.target.value))" /></label>
        <label class="col-md-3">Общий размер, МБ<input class="form-control mt-1" type="number" min="1" max="50" :value="(check.max_total_bytes || 52428800)/1048576" @change="set('check','max_total_bytes',Math.round(Number($event.target.value)*1048576))" /></label>
      </template>
      <label v-if="checkType === 'checker'" class="col-12">Код функции проверки на Python
        <textarea class="form-control font-monospace mt-1" rows="8" :value="check.checker_code || ''" @input="set('check', 'checker_code', $event.target.value)" />
      </label>
      <div v-if="checkType === 'tests_then_ai'" class="col-12">
        <p class="form-text">Тесты дают диагностические факты. Итоговый балл — сумма оценок по критериям; сумма весов должна совпадать с баллом вопроса. Описания и инструкции доступны только преподавателю и ИИ.</p>
        <label>Шаг оценки<select class="form-select" :value="check.score_step || 1" @change="set('check','score_step',Number($event.target.value))"><option :value="1">1</option><option :value="0.5">0.5</option></select></label>
        <h6 class="mt-3">Критерии и веса</h6>
        <div v-for="(row,i) in rubric" :key="i" class="row g-2 mb-3">
          <label class="col-md-8">Название<input class="form-control" :value="row.title" @input="setRow('rubric_criteria',rubric,i,'title',$event.target.value)" /></label>
          <label class="col-md-4">Максимальный балл<input type="number" class="form-control" min="0.5" :step="check.score_step || 1" :value="row.maximum" @change="setRow('rubric_criteria',rubric,i,'maximum',Number($event.target.value))" /></label>
          <label class="col-12">Приватное описание<textarea class="form-control" :value="row.description" @input="setRow('rubric_criteria',rubric,i,'description',$event.target.value)" /></label>
          <button type="button" class="btn btn-sm btn-outline-danger" @click="set('check','rubric_criteria',rubric.filter((_,j)=>i!==j))">Удалить критерий</button>
        </div>
        <button type="button" class="btn btn-sm btn-outline-secondary" @click="set('check','rubric_criteria',[...rubric,{title:'',maximum:1,description:''}])">Добавить критерий</button>
        <h6 class="mt-3">Группы тестов</h6>
        <div v-for="(row,i) in groups" :key="i" class="row g-2 mb-2">
          <label class="col-md-4">ID группы<input class="form-control" :value="row.id" @input="setRow('groups',groups,i,'id',$event.target.value)" /></label>
          <label class="col-md-6">Название<input class="form-control" :value="row.name" @input="setRow('groups',groups,i,'name',$event.target.value)" /></label>
          <button type="button" class="col-md-2 btn btn-sm btn-outline-danger" @click="set('check','groups',groups.filter((_,j)=>i!==j))">Удалить</button>
        </div>
        <button type="button" class="btn btn-sm btn-outline-secondary" @click="addGroup">Добавить группу</button>
      </div>
      <div v-if="['docker','tests_then_ai'].includes(checkType)" class="col-12">
        <label class="d-block mb-3">Время на тест, секунд<input class="form-control mt-1" type="number" min="0.1" max="30" step="0.1" :value="check.time_limit_ms !== undefined ? check.time_limit_ms / 1000 : (check.time_limit ?? 5)" @change="setTimeLimit(Number($event.target.value))" /></label>
        <div v-for="(item, i) in dockerTests" :key="i" class="row g-2 mb-3">
          <label class="col-md-6">Название теста<input class="form-control" :value="item.name || ''" @input="setTest(i,'name',$event.target.value)" /></label>
          <label v-if="checkType === 'tests_then_ai'" class="col-md-6">Группа<select class="form-select" :value="item.group || ''" @change="setTest(i,'group',$event.target.value)"><option value="">Выберите группу</option><option v-for="g in groups" :key="g.id" :value="g.id">{{ g.name || g.id }}</option></select></label>
          <label class="col-md-5">Входные данные {{ i + 1 }}
            <textarea class="form-control font-monospace" rows="3" :value="item.input" @input="setTest(i, 'input', $event.target.value)" />
          </label>
          <label class="col-md-5">Ожидаемый вывод
            <textarea class="form-control font-monospace" rows="3" :value="item.expected" @input="setTest(i, 'expected', $event.target.value)" />
          </label>
          <div class="col-md-2 align-self-end"><IconAction icon="delete" label="Удалить пример" tone="danger" @click="set('check', 'tests', dockerTests.filter((_, index) => index !== i))" /></div>
          <label class="col-12 form-check ms-2"><input class="form-check-input" type="checkbox" :checked="!item.hidden" @change="setTest(i,'hidden',!$event.target.checked)" />Показать ученику ввод и ожидаемый вывод</label>
        </div>
        <button type="button" class="btn btn-sm btn-outline-secondary" @click="set('check', 'tests', [...dockerTests, { input: '', expected: '' }])">Добавить пример проверки</button>
      </div>
      <template v-if="checkType === 'exact'">
        <label class="col-md-6"><input type="checkbox" :checked="check.case_sensitive ?? false" @change="set('check', 'case_sensitive', $event.target.checked)" /> Учитывать регистр</label>
        <label class="col-md-6"><input type="checkbox" :checked="check.trim ?? true" @change="set('check', 'trim', $event.target.checked)" /> Убирать пробелы по краям</label>
        <label v-if="!['text_input', 'code_input'].includes(type)" class="col-12"><input type="checkbox" :checked="check.partial_scoring ?? true" @change="set('check', 'partial_scoring', $event.target.checked)" /> Начислять баллы за частично верный ответ</label>
      </template>
    </fieldset>
    <QuestionFiles v-if="['ai','docker','tests_then_ai','manual'].includes(checkType) && questionId" :key="questionId" :question-id="questionId" />
    <p v-else-if="['ai','docker','tests_then_ai','manual'].includes(checkType)" class="form-text">Загрузить материалы можно после первого сохранения вопроса.</p>
    <details class="mt-3" :open="!valid || !['text_input', 'code_input'].includes(type)">
      <summary class="fw-semibold">Дополнительные настройки (JSON)</summary>
      <div class="row g-3 mt-1">
        <label class="col-md-6">Настройки проверки
          <textarea :value="checkConfig" class="form-control font-monospace small mt-1" rows="8" spellcheck="false" @input="$emit('update:checkConfig', $event.target.value)" />
        </label>
        <label class="col-md-6">Настройки отображения
          <textarea :value="uiConfig" class="form-control font-monospace small mt-1" rows="8" spellcheck="false" @input="$emit('update:uiConfig', $event.target.value)" />
        </label>
      </div>
    </details>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import QuestionFiles from './QuestionFiles.vue'
const props = defineProps({ questionId:Number, type: String, checkType: String, checkConfig: String, uiConfig: String })
const emit = defineEmits(['update:checkConfig', 'update:uiConfig'])
function parse(value) {
  try {
    const parsed = JSON.parse(value || '{}')
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : null
  } catch { return null }
}
const valid = computed(() => !!parse(props.checkConfig) && !!parse(props.uiConfig))
const check = computed(() => parse(props.checkConfig) || {})
const ui = computed(() => parse(props.uiConfig) || {})
const rubric = computed(() => Array.isArray(check.value.rubric_criteria) ? check.value.rubric_criteria : [])
const groups = computed(() => Array.isArray(check.value.groups) ? check.value.groups : [])
function addGroup() {
  const ids = new Set(groups.value.map(group => group.id))
  let number = 1
  while (ids.has(`group_${number}`)) number++
  set('check', 'groups', [...groups.value, { id: `group_${number}`, name: '' }])
}
function setRow(key,rows,index,field,value) { set('check',key,rows.map((row,i)=>i===index?{...row,[field]:value}:row)) }
const dockerTests = computed(() => Array.isArray(check.value.tests) ? check.value.tests : [])
const modes={files:'Файлы',code:'Вставить код',text:'Текст',project:'Несколько файлов кода',repository:'GitHub'}
const availableModes=computed(()=>Object.fromEntries(Object.entries(modes).filter(([key])=>key!=='text' || !['docker','tests_then_ai'].includes(props.checkType))))
const submissionModes=computed(()=>check.value.submission_modes || (props.type==='code_input'?['code']:['text']))
function toggleMode(mode,enabled){set('check','submission_modes',enabled?[...submissionModes.value,mode]:submissionModes.value.filter(m=>m!==mode))}
function set(target, key, value) {
  if (!valid.value) return
  const source = target === 'check' ? check.value : ui.value
  // Retain configuration keys this form does not know about.
  emit(`update:${target}Config`, JSON.stringify({ ...source, [key]: value }, null, 2))
}
function setLanguage(value) { set('ui', 'lang', value); set('check', 'lang', value) }
function setTimeLimit(value) {
  if (!valid.value) return
  const updated = { ...check.value, time_limit: value }
  delete updated.time_limit_ms
  emit('update:checkConfig', JSON.stringify(updated, null, 2))
}
function setTest(index, key, value) {
  set('check', 'tests', dockerTests.value.map((item, i) => i === index ? { ...item, [key]: value } : item))
}
</script>
