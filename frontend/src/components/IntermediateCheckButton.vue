<template>
  <div v-if="question.allow_intermediate_check && question.check_type !== 'manual' && !readonly">
    <button type="button" class="btn btn-sm btn-primary"
      :disabled="busy || (result?.check_state && !['pending', 'error'].includes(result.check_state))"
      :aria-busy="busy || result?.check_state === 'checking' || undefined"
      @click="$emit('check')">
      <AppIcon name="play" />Проверить
    </button>
  </div>
</template>

<script setup>
defineProps({ question: Object, result: Object, readonly: Boolean, busy: Boolean })
defineEmits(['check'])
</script>
