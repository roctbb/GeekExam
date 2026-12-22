<template>
  <div v-if="question.allow_intermediate_check && question.check_type !== 'manual' && !readonly">
    <button type="button" class="btn btn-sm btn-primary"
      :disabled="busy || !canCheck"
      :aria-busy="busy || result?.check_state === 'checking' || undefined"
      @click="$emit('check')">
      <AppIcon name="play" />Проверить
    </button>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({ question: Object, result: Object, readonly: Boolean, busy: Boolean, allowRepeat: Boolean })
const canCheck = computed(() => {
  const state = props.result?.check_state
  return !state || ['pending', 'error'].includes(state) || (props.allowRepeat && state === 'intermediate')
})
defineEmits(['check'])
</script>
