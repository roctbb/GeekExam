<template>
  <section class="card mb-3" aria-labelledby="test-instructions-title">
    <div class="card-header" id="test-instructions-title">Пояснение к работе</div>
    <div class="card-body">
      <MarkdownBody :source="source" />
      <div class="d-flex justify-content-end mt-3">
        <button type="button" class="btn btn-primary btn-sm" :disabled="disabled" @click="$emit('continue')">
          К первому заданию<AppIcon name="arrow-right" class="ge-icon-trailing" />
        </button>
      </div>
    </div>
  </section>
</template>

<script setup>
import MarkdownBody from './MarkdownBody.vue'

defineProps({ source: { type: String, required: true }, disabled: Boolean })
defineEmits(['continue'])
</script>
