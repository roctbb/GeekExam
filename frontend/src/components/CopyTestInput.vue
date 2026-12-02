<template>
  <button type="button" class="btn btn-sm btn-outline-secondary" :disabled="busy" :aria-label="copied ? 'Ввод скопирован' : 'Скопировать ввод'" :title="copied ? 'Ввод скопирован' : 'Скопировать ввод'" @click="copy">
    <span v-if="busy" class="spinner-border spinner-border-sm" aria-hidden="true" /><AppIcon v-else :name="copied ? 'check' : 'copy'" />
  </button>
  <span v-if="error" class="text-danger small" role="alert">{{ error }}</span>
</template>
<script setup>
import {ref} from 'vue'
import api from '../api'
import {copyTestInput} from '../utils/testClipboard'
const props=defineProps({field:{type:Object,required:true}})
const busy=ref(false),copied=ref(false),error=ref('')
async function copy(){
  busy.value=true;copied.value=false;error.value=''
  try{await copyTestInput(props.field,{load:async path=>(await api.download(path)).data});copied.value=true}
  catch{error.value='Не удалось скопировать ввод. Его можно скачать.'}
  finally{busy.value=false}
}
</script>
