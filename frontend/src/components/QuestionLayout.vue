<template>
  <div class="question-layout" :class="{'question-layout-split': split}" :style="{'--ge-condition-height': `${conditionHeight}px`}">
    <div ref="condition" class="question-condition"><slot name="condition" /></div>
    <div class="question-answer"><slot /></div>
  </div>
</template>

<script setup>
import {onMounted, onBeforeUnmount, ref} from 'vue'
defineProps({split:Boolean})
const condition=ref(null),conditionHeight=ref(160)
let observer
onMounted(()=>{
  observer=new ResizeObserver(([entry])=>{conditionHeight.value=Math.max(96,Math.ceil(entry.contentRect.height))})
  observer.observe(condition.value)
})
onBeforeUnmount(()=>observer?.disconnect())
</script>

<style scoped>
.question-layout { --ge-editor-min-height: 160px; --ge-editor-max-height: none; }
.question-condition { display: flow-root; }
.question-condition, .question-answer { min-width: 0; }
@media (min-width: 1000px) {
  .question-layout-split { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr); gap: 1.5rem; align-items: start; --ge-editor-min-height: var(--ge-condition-height, 160px); }
}
</style>
