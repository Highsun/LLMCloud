<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { searchTasks, supports, workspace } from "../workspace";
import AppIcon from "./AppIcon.vue";

const keyword = ref(workspace.taskSearch.q || "");
const dialog = ref(null);
const start = ref("");
const end = ref("");
const disabled = computed(() => !supports("/tasks"));
const hasTime = computed(() => Boolean(workspace.taskSearch.created_from || workspace.taskSearch.created_before));
let timer;

function runSearch({ created_from, created_before } = workspace.taskSearch) {
  clearTimeout(timer);
  const q = keyword.value.trim();
  const filters = {};
  if (q) filters.q = q;
  if (created_from) filters.created_from = created_from;
  if (created_before) filters.created_before = created_before;
  if (!disabled.value) searchTasks(filters);
}

watch(keyword, (text) => {
  clearTimeout(timer);
  if (text.trim() === (workspace.taskSearch.q || "")) return;
  if (!text.trim()) runSearch();
  else timer = setTimeout(runSearch, 350);
});
watch(() => workspace.taskSearch.q, (value) => {
  if (keyword.value.trim() !== (value || "")) keyword.value = value || "";
});
onBeforeUnmount(() => clearTimeout(timer));

// datetime-local uses wall time. Convert each boundary separately for local DST changes.
function localMinute(date) {
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}
const appliedRange = computed(() => {
  const { created_from, created_before } = workspace.taskSearch;
  return {
    start: created_from ? localMinute(new Date(created_from)) : "",
    end: created_before ? localMinute(new Date(Date.parse(created_before) - 60000)) : "",
  };
});
const rangeLabel = computed(() => {
  const from = appliedRange.value.start.replace("T", " ");
  const to = appliedRange.value.end.replace("T", " ");
  if (from && to && from.slice(0, 10) === to.slice(0, 10)) {
    if (from.endsWith("00:00") && to.endsWith("23:59")) return from.slice(0, 10);
    return from === to ? from : from + " 至 " + to.slice(11);
  }
  if (from && to) return from + " 至 " + to;
  return from ? from + " 起" : to ? "截至 " + to : "";
});
function openTime() {
  start.value = appliedRange.value.start;
  end.value = appliedRange.value.end;
  dialog.value.showModal();
}
function recentDays(days) {
  const today = new Date();
  const first = new Date(today);
  first.setDate(today.getDate() - days + 1);
  start.value = localMinute(first).slice(0, 10) + "T00:00";
  end.value = localMinute(today).slice(0, 10) + "T23:59";
}
function applyTime() {
  // The end minute displayed in the form is inclusive.
  runSearch({
    created_from: start.value && new Date(start.value).toISOString(),
    created_before: end.value && new Date(Date.parse(end.value) + 60000).toISOString(),
  });
  dialog.value.close();
}
</script>

<template>
  <div class="task-search" role="search" aria-label="搜索训练任务">
    <form class="keyword" @submit.prevent="runSearch()">
      <AppIcon name="search" size="17" />
      <input v-model="keyword" type="search" maxlength="80" aria-label="搜索任务名称或编号"
        placeholder="搜索任务名称或编号" autocomplete="off" :disabled="disabled" />
    </form>
    <button type="button" class="time-filter" :class="{ active: hasTime }" :disabled="disabled"
      aria-haspopup="dialog" :title="rangeLabel || '按创建时间筛选'" @click="openTime">
      <AppIcon name="calendar" size="16" />创建时间<AppIcon name="chevron" size="13" class="down" />
    </button>
    <button v-if="hasTime" type="button" class="time-chip" :title="rangeLabel" aria-label="清除创建时间筛选"
      @click="runSearch({})">{{ rangeLabel }}<AppIcon name="close" size="14" /></button>

    <dialog ref="dialog" class="detail-dialog" aria-labelledby="time-heading">
      <form @submit.prevent="applyTime">
        <div class="section-heading">
          <h2 id="time-heading">按创建时间筛选</h2>
          <button type="button" class="icon-button" aria-label="关闭时间筛选" @click="dialog.close()">
            <AppIcon name="close" size="18" />
          </button>
        </div>
        <div class="presets">
          <button v-for="[days, label] in [[1, '今天'], [7, '近 7 天'], [30, '近 30 天']]" :key="days"
            type="button" class="button compact secondary" @click="recentDays(days)">{{ label }}</button>
        </div>
        <div class="bounds">
          <label class="field-label">开始时间
            <input v-model="start" type="datetime-local" min="0001-01-01T00:00" max="9999-12-31T23:59" />
          </label>
          <label class="field-label">结束时间
            <input v-model="end" type="datetime-local" :min="start || '0001-01-01T00:00'" max="9999-12-31T23:59" />
          </label>
        </div>
        <p v-if="start && end && start > end" class="field-help range-error" role="alert">结束时间不能早于开始时间。</p>
        <p v-else class="field-help">按本地时间筛选，包含结束分钟。留空的一端不限时间。</p>
        <div class="time-actions">
          <button type="button" class="text-button" @click="start = end = ''">重置</button>
          <button type="button" class="button secondary" @click="dialog.close()">取消</button>
          <button class="button primary" type="submit">应用筛选</button>
        </div>
      </form>
    </dialog>
  </div>
</template>

<style scoped>
.task-search {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 8px;
  width: min(100%, 420px);
  justify-self: start;
}
.keyword { position: relative; min-width: 0; }
.keyword svg { position: absolute; left: 11px; top: 50%; transform: translateY(-50%); color: var(--muted); pointer-events: none; }
.keyword input, .time-filter {
  min-height: 38px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--surface);
  font-size: 12px;
}
.keyword input { padding-left: 35px; }
.time-filter, .time-chip, .time-actions, .presets { display: flex; align-items: center; gap: 8px; }
.time-filter { color: var(--muted); white-space: nowrap; }
.down { transform: rotate(90deg); }
.time-filter:hover, .keyword input:hover { border-color: var(--border-strong); }
.time-filter.active, .time-chip { color: var(--accent-dark); background: var(--accent-soft); }
.time-chip { grid-column: 1 / -1; justify-self: start; padding: 5px 9px; border: 0; border-radius: 5px; font-size: 11px; }
.time-chip svg { flex-shrink: 0; }
.bounds { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.bounds input { display: block; margin-top: 8px; min-width: 0; }
.range-error { color: var(--danger); }
.time-actions { margin-top: 22px; }
.time-actions .text-button { margin-right: auto; }
@container (max-width: 875px) {
  .task-search { grid-column: 1 / -1; width: 100%; }
}
@container (max-width: 360px) {
  .time-filter { gap: 4px; padding-inline: 8px; }
  .down { display: none; }
}
@media (max-width: 560px) {
  .bounds { grid-template-columns: minmax(0, 1fr); gap: 0; }
  .detail-dialog { padding: 18px; }
}
</style>
