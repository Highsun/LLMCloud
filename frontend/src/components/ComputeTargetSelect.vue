<script setup>
import { computed } from "vue";
import { formatDate, workspace } from "../workspace";

const props = defineProps({
  id: { type: String, required: true },
  modelValue: { type: String, required: true },
  original: Boolean,
  disabled: Boolean,
});
defineEmits(["update:modelValue"]);
const nodes = computed(() => workspace.compute?.nodes.filter((node) => node.kind === "personal") || []);
const unavailable = computed(() => props.modelValue && props.modelValue !== "platform" &&
  !nodes.value.some((node) => node.id === props.modelValue));
</script>

<template>
  <label class="field-label" :for="id">算力来源</label>
  <select :id="id" :value="modelValue" :disabled="disabled" @change="$emit('update:modelValue', $event.target.value)">
    <option v-if="original" value="">沿用任务的算力来源</option>
    <option v-else value="" disabled>请选择算力来源</option>
    <option value="platform" :disabled="!workspace.compute?.platform_allowed">
      平台 GPU · {{ workspace.compute?.platform_online ? "在线" : "离线" }}
    </option>
    <option v-if="unavailable" :value="modelValue" disabled>原选节点不可用</option>
    <optgroup v-if="nodes.length" label="我的 GPU">
      <option v-for="node in nodes" :key="node.id" :value="node.id">
        {{ node.name }} · {{ node.online ? "在线" : "离线" }} · {{ formatDate(node.last_seen ? node.last_seen * 1000 : null) }}
      </option>
    </optgroup>
  </select>
  <p v-if="workspace.compute?.platform_allowed === false" class="field-help">
    当前账号未获平台 GPU 使用权限，请联系管理员。
  </p>
</template>
