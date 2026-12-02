<template>
  <div class="execution-progress" role="status" aria-live="polite">
    <div><strong>{{ label }}</strong><span v-if="progress?.total && active">{{ progress.completed || 0 }} / {{ progress.total }}</span></div>
    <progress v-if="active" :value="progress?.phase==='testing' && progress.total ? progress.completed || 0 : undefined" :max="progress?.total || 1" :aria-label="label" />
  </div>
</template>
<script setup>
import {computed} from 'vue'
import {executionProgressLabel} from '../utils/executionMonitor'
const props=defineProps({progress:Object})
const active=computed(()=>!['completed','error'].includes(props.progress?.phase))
const label=computed(()=>executionProgressLabel(props.progress || {phase:'queued'},false))
</script>
<style scoped>
.execution-progress{padding:10px 0;color:var(--bs-body-color);min-width:0}.execution-progress>div{display:flex;justify-content:space-between;align-items:center;gap:12px;font-size:12px}.execution-progress strong{font-weight:500}.execution-progress span{font-variant-numeric:tabular-nums;color:var(--bs-secondary-color);white-space:nowrap}progress{display:block;width:100%;height:4px;margin-top:8px;accent-color:var(--bs-primary);border:0;border-radius:4px;overflow:hidden}progress::-webkit-progress-bar{background:var(--bs-tertiary-bg)}progress::-webkit-progress-value{background:var(--bs-primary)}
</style>
