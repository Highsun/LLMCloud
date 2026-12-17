<script setup>
defineProps({ task: { type: Object, required: true } });
</script>

<template>
  <strong v-if="task.name" class="task-name" :title="task.name">{{ task.name }}</strong>
  <strong v-else class="mono">{{ task.id.slice(0, 8) }}</strong>
  <small><template v-if="task.name"><span class="mono">{{ task.id.slice(0, 8) }}</span> · </template>{{ task.base_model?.split("/").at(-1) || "—" }}</small>
</template>

<style scoped>
.task-name {
  display: block;
  max-width: 260px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
