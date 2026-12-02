<template>
  <div class="test-fields">
    <div v-for="(label,key) in fields" :key="key" class="test-field" :class="{'test-error':key==='error'}" v-show="test[key]">
      <template v-if="test[key]">
        <div class="field-label"><span>{{ label }}</span><CopyTestInput v-if="key==='input'" :field="test[key]" /></div>
        <pre v-if="test[key].type==='inline'">{{ test[key].text || '(пусто)' }}</pre>
        <AttemptDownload v-else :url="test[key].download_url">Скачать · {{ test[key].bytes }} байт</AttemptDownload>
      </template>
    </div>
  </div>
</template>
<script setup>
import AttemptDownload from './AttemptDownload.vue'
import CopyTestInput from './CopyTestInput.vue'
defineProps({test:{type:Object,required:true}})
const fields={input:'Ввод',expected:'Ожидалось',actual:'Получено',error:'Ошибка'}
</script>
<style scoped>
.test-fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;padding:12px 0}.test-field{min-width:0}.field-label{display:flex;justify-content:space-between;align-items:center;min-height:28px;gap:8px;color:var(--bs-secondary-color);font-size:12px}.field-label :deep(button){border:0;padding:3px 6px;font-size:12px}.test-error{grid-column:1/-1}pre{margin:5px 0 0;padding:10px;max-height:230px;overflow:auto;background:var(--bs-tertiary-bg);border-radius:4px;color:var(--bs-body-color);font:13px/1.6 monospace;white-space:pre-wrap;overflow-wrap:anywhere}.test-error pre{color:var(--bs-danger)}@media(max-width:600px){.test-fields{grid-template-columns:1fr}}
</style>
