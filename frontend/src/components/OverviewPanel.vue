<script setup>
import { computed } from "vue";
import { formatDate, supports, taskStates, workspace } from "../workspace";
import TaskLabel from "./TaskLabel.vue";
import AppIcon from "./AppIcon.vue";
import EmptyState from "./EmptyState.vue";

const recent = computed(() => workspace.tasks?.items.slice(0, 5) || []);
const hasTaskSearch = computed(() => Object.keys(workspace.taskSearch).length > 0);
const hasTaskFilter = computed(() => workspace.taskStatus !== "ALL" || workspace.taskPage !== 1 || hasTaskSearch.value);
const modelName = computed(() => workspace.models[0]?.id?.split("/").at(-1) || "");
const summaries = computed(() => [
  { label: "数据集", value: workspace.datasets?.total ?? "—", icon: "data" },
  { label: "训练任务", value: workspace.tasks && workspace.taskStatus === "ALL" && !hasTaskSearch.value ? workspace.tasks.total : "—", icon: "activity" },
  { label: "基础模型", value: workspace.models.length || "—", icon: "layers", note: modelName.value },
  { label: "调度策略", value: "单 GPU 串行", icon: "chip" },
]);
const services = computed(() => [
  { label: "数据集", detail: "上传和校验", ready: supports("/datasets", "post") },
  { label: "训练", detail: "提交任务", ready: supports("/tasks", "post") },
  { label: "推理", detail: "对照模型回答", ready: supports("/inference", "post") },
]);
</script>

<template>
  <div class="page-heading">
    <h1>工作台总览</h1>
    <a class="button primary" href="#training"><AppIcon name="plus" size="17" />新建微调</a>
  </div>

  <section class="panel overview-summary" aria-labelledby="summary-title">
    <div class="section-heading"><h2 id="summary-title">工作区概况</h2></div>
    <dl class="summary-grid">
      <div v-for="item in summaries" :key="item.label" class="summary-tile">
        <dt><AppIcon :name="item.icon" size="16" />{{ item.label }}</dt>
        <dd :class="{ 'summary-text': item.icon === 'chip' }">{{ item.value }}</dd>
        <dd v-if="item.note" class="summary-note">{{ item.note }}</dd>
      </div>
    </dl>
  </section>

  <div class="dashboard">
    <section class="panel activity-panel" aria-labelledby="activity-title">
      <div class="section-heading">
        <div>
          <h2 id="activity-title">{{ hasTaskFilter ? "当前任务" : "近期训练" }}</h2>
          <p v-if="hasTaskFilter" class="field-help">沿用任务页筛选与页码。</p>
        </div>
        <a class="button secondary compact" href="#tasks">全部任务<AppIcon name="arrow" size="14" /></a>
      </div>
      <div v-if="recent.length" class="table-scroll">
        <table class="activity-table">
          <thead><tr><th>任务</th><th>状态</th><th>训练进度</th><th class="activity-time">创建时间</th></tr></thead>
          <tbody>
            <tr v-for="task in recent" :key="task.id">
              <td>
                <TaskLabel :task="task" />
                <small class="activity-mobile-time">{{ formatDate(task.created_at) }}</small>
              </td>
              <td><span class="badge" :class="taskStates[task.status]?.tone || 'neutral'">{{ taskStates[task.status]?.label || task.status }}</span></td>
              <td>
                <div v-if="task.total_steps > 0 && Number.isFinite(task.progress)" class="activity-progress">
                  <progress :value="task.progress" max="1" :aria-label="`任务 ${task.name || task.id.slice(0, 8)} 的训练进度`" />
                  <span>{{ Math.round(task.progress * 100) }}%</span>
                </div>
                <span v-else class="muted">—</span>
              </td>
              <td class="activity-time">{{ formatDate(task.created_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <EmptyState v-else icon="activity"
        :title="workspace.tasks ? (hasTaskFilter ? '当前列表为空' : '还没有训练任务') : '暂时无法读取任务'"
        :description="workspace.tasks ? (hasTaskFilter ? '在任务页调整筛选或页码。' : '提交微调后，这里会显示训练进度。') : '任务接口就绪后，这里会显示最近提交的任务。'" />
    </section>

    <section class="panel service-panel" aria-labelledby="services-title">
      <div class="section-heading"><h2 id="services-title">接口状态</h2></div>
      <dl class="service-list">
        <div v-for="service in services" :key="service.label" class="service-row">
          <dt>{{ service.label }}<small>{{ service.detail }}</small></dt>
          <dd><span class="status-dot" :class="service.ready ? 'green' : 'muted-dot'" aria-hidden="true" />{{ service.ready ? "可用" : "待就绪" }}</dd>
        </div>
      </dl>
      <p class="library-note">这里显示接口是否可用。GPU 占用情况见任务或推理反馈。</p>
    </section>
  </div>
</template>
