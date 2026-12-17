<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import { request } from "../api";
import {
  formatDate,
  cancelTaskRequest,
  loadTasks,
  pollTasks,
  searchTasks,
  selectTaskStatus,
  submissionState,
  supports,
  taskStates,
  workspace,
} from "../workspace";
import TaskSearch from "./TaskSearch.vue";
import TaskLabel from "./TaskLabel.vue";
import AppIcon from "./AppIcon.vue";
import EmptyState from "./EmptyState.vue";
import ErrorNotice from "./ErrorNotice.vue";
import LossChart from "./LossChart.vue";
import TaskLogs from "./TaskLogs.vue";
import { createTaskPolling } from "../task-polling";
import { progressLabel, validateTaskDetail } from "../task-detail";
import { createTaskObservability } from "../task-observability";
import { createTaskDownload } from "../task-download";
import { executionLabels } from "../compute";

const filter = computed(() => workspace.taskStatus);
const selected = ref(null);
const detailPanel = ref(null);
const tab = ref("config");
const observations = reactive({});
const observer = createTaskObservability({ state: observations, request, supports });
const metrics = computed(() => observations.metrics.points);
const refreshingObservations = computed(() => observations.metrics.loading || observations.logs.loading);
const detailError = ref(null);
const cancelError = ref(null);
const cancelling = ref(false);
const downloadState = reactive({});
const downloader = createTaskDownload({ state: downloadState });
const downloading = computed(() => downloadState.busy);
const downloadError = computed(() => downloadState.error);
const polling = ref(true);
const detailLoading = ref(false);
const visibleTasks = computed(() => workspace.tasks?.items || []);
const searching = computed(() => Object.keys(workspace.taskSearch).length > 0);
const totalPages = computed(() => workspace.taskPagination?.total_pages ?? 0);
const jumpPage = ref("");
watch([filter, () => workspace.taskPage, () => workspace.taskSearch], () => {
  jumpPage.value = "";
});

function jumpToPage() {
  const page = jumpPage.value;
  if (!Number.isSafeInteger(page) || page < 1 || page > totalPages.value) return;
  if (page !== workspace.taskPage) loadTasks(page);
  jumpPage.value = "";
}

let alive = true,
  sequence = 0,
  detailController;
const stateOf = (status) =>
  taskStates[status] || { label: status || "未知", tone: "neutral" };

const canRename = computed(() => supports("/tasks/{task_id}", "patch"));
const renameDialog = ref(null);
const renameInput = ref(null);
const editing = ref(null);
const saving = ref(false);
const renameError = ref(null);

async function startRename(task) {
  editing.value = { id: task.id, name: task.name || "" };
  renameError.value = null;
  await nextTick();
  renameDialog.value.showModal();
  renameInput.value.select();
}

async function saveName() {
  if (saving.value) return;
  const { id, name } = editing.value;
  saving.value = true;
  renameError.value = null;
  try {
    const data = await request(`/tasks/${encodeURIComponent(id)}`, {
      method: "PATCH", body: { name: name.trim() || null },
    });
    if (!alive) return;
    const updated = validateTaskDetail(data, id);
    if (selected.value?.id === id) {
      // Keep any newer progress received while PATCH was in flight.
      if (selected.value.status) selected.value.name = updated.name;
      if (detailLoading.value || !selected.value.status) {
        sequence++;
        detailController?.abort();
        detailLoading.value = false;
        readDetail(id);
      }
    }
    renameDialog.value.close();
    loadTasks();
  } catch (error) {
    renameError.value = error;
  } finally {
    saving.value = false;
  }
}

async function openDetail(id) {
  readDetail(id, true);
  await nextTick();
  const panel = detailPanel.value;
  if (!panel || selected.value?.id !== id) return;
  panel.focus({ preventScroll: true });
  panel.scrollIntoView({
    block: "start",
    behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
  });
}

async function readDetail(id, isNew = false, manual = false) {
  if (!supports('/tasks/{task_id}')) return;
  if (detailLoading.value && !isNew) return;
  detailController?.abort();
  detailController = new AbortController();
  const signal = detailController.signal;
  const current = ++sequence;
  detailLoading.value = true;
  if (isNew) {
    selected.value = { id };
    observer.select(id);
    downloader.select(id);
    detailError.value = null;
    cancelError.value = null;
  }
  try {
    const data = await request(`/tasks/${encodeURIComponent(id)}`, { signal });
    if (current !== sequence || !alive) return;
    selected.value = validateTaskDetail(data, id);
    detailError.value = null;
    observer.setStatus(selected.value.status);
    observer.refresh({ force: manual || !polling.value });
  } catch (error) {
    if (current === sequence && alive) detailError.value = error;
  } finally {
    if (current === sequence && alive) detailLoading.value = false;
  }
}
async function cancelQueued() {
  if (cancelling.value || !selected.value?.execution || selected.value.status !== "QUEUED") return;
  const id = selected.value.id;
  cancelling.value = true;
  cancelError.value = null;
  try {
    await request(`/tasks/${encodeURIComponent(id)}/cancel`, { method: "POST" });
  } catch (error) {
    if (selected.value?.id === id) cancelError.value = error;
  } finally {
    cancelling.value = false;
    if (selected.value?.id === id) {
      await Promise.allSettled([readDetail(id, false, true), pollTasks()]);
    }
  }
}

const taskPolling = createTaskPolling({
  shouldPoll: () =>
    alive && polling.value && !document.hidden && supports("/tasks"),
  async refresh() {
    await Promise.allSettled([
      pollTasks(),
      selected.value && !["COMPLETED", "FAILED"].includes(selected.value.status)
        ? readDetail(selected.value.id) : Promise.resolve(),
    ]);
  },
});
const observationPolling = createTaskPolling({
  shouldPoll: () => alive && polling.value && !document.hidden && observer.needsRefresh(),
  refresh: () => observer.refresh(),
});
function updatePolling() {
  if (polling.value && !document.hidden) {
    taskPolling.start();
    observationPolling.start();
    observer.resume();
    observer.refresh();
  } else {
    taskPolling.stop();
    observationPolling.stop();
    observer.pause();
  }
  if (document.hidden) {
    cancelTaskRequest();
    ++sequence;
    detailController?.abort();
    detailLoading.value = false;
  }
}
function closeDetail() {
  sequence++;
  detailController?.abort();
  observer.select(null);
  downloader.select(null);
  selected.value = null;
  detailLoading.value = false;
}
onMounted(() => {
  if (!document.hidden && supports("/tasks") && !workspace.taskLoading)
    loadTasks();
  document.addEventListener("visibilitychange", updatePolling);
  updatePolling();
});
watch(polling, updatePolling);
watch(() => supports('/tasks/{task_id}'), (available) => {
  if (available && submissionState.intent?.taskId && !selected.value && typeof document !== 'undefined' && !document.hidden)
    readDetail(submissionState.intent.taskId, true);
}, { immediate: true });
watch(() => [supports('/tasks/{task_id}/metrics'), supports('/tasks/{task_id}/logs')], () => {
  observer.pause();
  updatePolling();
});
watch(() => supports('/tasks/{task_id}/adapter'), (available) => {
  if (!available) downloader.cancel();
});
watch(() => selected.value?.status, (status) => {
  if (status !== 'COMPLETED') downloader.cancel();
});
onBeforeUnmount(() => {
  alive = false;
  sequence++;
  taskPolling.stop();
  observationPolling.stop();
  observer.dispose();
  downloader.dispose();
  document.removeEventListener("visibilitychange", updatePolling);
  cancelTaskRequest();
  detailController?.abort();
});
</script>

<template>
  <div class="page-heading">
    <div>
      <h1>训练任务</h1>
      <p>查看任务状态、Loss 和运行日志，下载已完成的 Adapter。</p>
    </div>
    <a class="button primary" href="#training"
      ><AppIcon name="plus" />新建微调</a
    >
  </div>
  <section class="panel task-list">
    <p v-if="submissionState.intent?.taskId" class="field-help">
      最近提交：<span class="mono">{{ submissionState.intent.taskId }}</span>
      <button class="text-button" :disabled="!supports('/tasks/{task_id}')" @click="readDetail(submissionState.intent.taskId, true)">查询原任务</button>
    </p>
    <div class="task-toolbar">
      <div class="segmented" aria-label="按状态筛选任务">
        <button
          v-for="[value, label] in [
            ['ALL', '全部'],
            ['PENDING', '待派发'],
            ['RUNNING', '训练中'],
            ['QUEUED', '排队中'],
            ['COMPLETED', '已完成'],
            ['FAILED', '失败'],
          ]"
          :key="value"
          :class="{ active: filter === value }"
          :aria-pressed="filter === value"
          :disabled="!supports('/tasks')"
          @click="selectTaskStatus(value)"
        >
          {{ label }}
        </button>
      </div>
      <TaskSearch />
      <div class="toolbar-actions">
        <label class="checkbox-label"
          ><input v-model="polling" type="checkbox" />每 2 秒刷新</label
        ><button
          class="icon-button"
          aria-label="刷新任务"
          :aria-busy="workspace.taskLoading"
          :disabled="!supports('/tasks')"
          @click="loadTasks()"
        >
          <AppIcon
            name="refresh"
            :class="{ spinning: workspace.taskLoading }"
            size="17"
          />
        </button>
      </div>
    </div>
    <ErrorNotice :error="workspace.taskError" />
    <div
      v-if="workspace.taskLoading && !workspace.tasks"
      class="loading-state"
      role="status"
    >
      <span class="loader" />正在读取任务…
    </div>
    <div v-else-if="visibleTasks.length" class="table-scroll">
      <table>
        <thead>
          <tr>
            <th>任务</th>
            <th>状态</th>
            <th>训练步数</th>
            <th>创建时间</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="task in visibleTasks" :key="task.id">
            <td>
              <TaskLabel :task="task" />
            </td>
            <td>
              <span class="badge" :class="stateOf(task.status).tone"
                ><i />{{ stateOf(task.status).label }}</span
              >
            </td>
            <td>
              {{ task.current_step ?? "—" }} / {{ task.total_steps ?? "—" }}
              <small>{{ progressLabel(task) }}</small>
            </td>
            <td>{{ formatDate(task.created_at) }}</td>
            <td>
              <div class="task-row-actions">
                <button v-if="canRename" class="text-button" @click="startRename(task)">重命名</button>
                <button class="text-button" :disabled="!supports('/tasks/{task_id}')" @click="openDetail(task.id)">
                  查看详情<AppIcon name="chevron" size="14" />
                </button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <EmptyState
      v-else-if="searching && workspace.tasks?.total === 0"
      icon="search"
      title="没有匹配的任务"
      description="请调整名称、创建时间或任务状态。"
    >
      <button class="button secondary compact" @click="searchTasks()">清空搜索条件</button>
    </EmptyState>
    <EmptyState
      v-else
      icon="activity"
      :title="
        workspace.taskError
          ? '任务列表读取失败'
          : workspace.tasks
            ? workspace.tasks.total > 0
              ? '当前页没有任务'
              : filter === 'ALL'
                ? '还没有训练任务'
                : '当前状态下没有任务'
            : '等待训练服务就绪'
      "
      :description="
        workspace.taskError
          ? '请重试刷新，也可以切换状态重新查询。'
          : workspace.tasks
            ? workspace.tasks.total > 0
              ? '任务数量可能已变化，请返回上一页或重新选择状态。'
              : '创建训练任务后，即可查看排队状态、训练指标和模型产物。'
            : '你可以先在配置微调中准备参数，任务服务就绪后再提交训练。'
      "
      ><a class="button secondary" href="#training"
        >配置微调<AppIcon name="arrow" size="16" /></a
    ></EmptyState>
    <div v-if="workspace.taskPagination" class="pagination">
      <span
        >本页 {{ workspace.tasks?.items.length ?? "—" }} 条 / 共
        {{ workspace.taskPagination.total }} 条 ·
        {{ filter === "ALL" ? "全部状态" : taskStates[filter].label }}</span
      >
      <div class="task-pages">
        <button
          class="icon-button"
          aria-label="上一页任务"
          :disabled="
            !supports('/tasks') || workspace.taskPage <= 1 || totalPages === 0
          "
          @click="loadTasks(workspace.taskPage - 1)"
        >
          <AppIcon name="chevron" class="rotate" size="16" /></button
        ><span
          >{{ totalPages ? workspace.taskPage : 0 }} / {{ totalPages }}</span
        ><button
          class="icon-button"
          aria-label="下一页任务"
          :disabled="!supports('/tasks') || workspace.taskPage >= totalPages"
          @click="loadTasks(workspace.taskPage + 1)"
        >
          <AppIcon name="chevron" size="16" />
        </button>
        <form v-if="totalPages > 1" class="page-jump" @submit.prevent="jumpToPage">
          <label for="task-page">前往</label>
          <input id="task-page" v-model.number="jumpPage" type="number" inputmode="numeric"
            aria-label="任务页码" min="1" :max="totalPages" required :disabled="!supports('/tasks')" />
          <span>页</span>
          <button class="button secondary compact" type="submit" :disabled="!supports('/tasks')">跳转</button>
        </form>
      </div>
    </div>
    <div class="panel-footer">
      <span>单 GPU 串行执行 · 训练与推理互斥</span
      ><span>状态来源：后端业务记录</span>
    </div>
  </section>
  <section
    v-if="selected"
    ref="detailPanel"
    class="panel task-detail"
    tabindex="-1"
    aria-labelledby="task-detail-heading"
    :aria-busy="detailLoading && !selected.status"
  >
    <div class="section-heading">
      <div>
        <h2 id="task-detail-heading">
          任务详情
          <span class="badge" :class="stateOf(selected.status).tone">{{
            selected.error_code === "TASK_CANCELLED" ? "已取消" : stateOf(selected.status).label
          }}</span>
        </h2>
        <strong v-if="selected.name" class="selected-name">{{ selected.name }}</strong>
        <p class="mono subtle">{{ selected.id }}</p>
      </div>
      <button
        class="icon-button"
        aria-label="关闭任务详情"
        @click="closeDetail"
      >
        <AppIcon name="close" />
      </button>
    </div>
    <ErrorNotice :error="detailError" />
    <ErrorNotice :error="cancelError" />
    <p v-if="selected.execution" class="field-help" role="status">
      {{ selected.execution.target.kind === "platform" ? "平台 GPU" : "我的 GPU" }} · {{ executionLabels[selected.execution.phase] }}
      <span v-if="selected.execution.diagnostic"> · {{ selected.execution.diagnostic }}</span>
    </p>
    <p v-if="selected.model_revision" class="field-help mono">{{ selected.base_model }} · {{ selected.model_revision }}</p>
    <p v-if="detailLoading && !selected.status" class="field-help" role="status">正在读取任务详情…</p>
    <div class="detail-actions">
      <button v-if="canRename && selected.status" class="text-button" @click="startRename(selected)">重命名</button>
      <button v-if="selected.execution && selected.status === 'QUEUED' && supports('/tasks/{task_id}/cancel', 'post')" class="text-button" :disabled="cancelling" @click="cancelQueued">取消排队</button>
      <button class="text-button" :aria-busy="detailLoading"
        :disabled="detailLoading || !supports('/tasks/{task_id}')"
        @click="readDetail(selected.id, false, true)">刷新任务详情</button>
      <button class="text-button" :aria-busy="refreshingObservations"
        :disabled="!selected.status || refreshingObservations || (!supports('/tasks/{task_id}/metrics') && !supports('/tasks/{task_id}/logs'))"
        @click="observer.refresh({ force: true })">刷新指标与日志</button>
    </div>
    <div v-if="selected.status" class="detail-stats">
      <div>
        <span>训练步数</span
        ><strong
          >{{ selected.current_step ?? "—" }}
          <small>/ {{ selected.total_steps ?? "—" }}</small></strong
        >
        <small class="task-progress-label">{{ progressLabel(selected) }}</small>
      </div>
      <div>
        <span>最新训练 Loss</span
        ><strong>{{
          observations.metrics.latestTrain?.loss.toFixed(4) ?? "—"
        }}</strong>
      </div>
      <div>
        <span>开始时间</span
        ><strong class="time-value">{{
          formatDate(selected.started_at)
        }}</strong>
      </div>
      <div>
        <span>结束时间</span
        ><strong class="time-value">{{
          formatDate(selected.finished_at)
        }}</strong>
      </div>
    </div>
    <p v-if="selected.error_code || selected.error_message" class="notice error-notice task-failure-notice" role="alert">
      <strong>{{ selected.error_code }}</strong> {{ selected.error_message }}
    </p>
    <div class="tabs" role="tablist" aria-label="任务详情">
      <button
        v-for="[value, label] in [
          ['metrics', 'Loss 曲线'],
          ['logs', '运行日志'],
          ['config', '配置快照'],
        ]"
        :id="`tab-${value}`"
        :key="value"
        role="tab"
        :aria-selected="tab === value"
        :class="{ active: tab === value }"
        :disabled="value !== 'config' && !supports(`/tasks/{task_id}/${value}`)"
        @click="tab = value"
      >
        {{ label }}
      </button>
    </div>
    <div role="tabpanel" :aria-labelledby="`tab-${tab}`">
      <template v-if="tab === 'metrics'"
        ><ErrorNotice :error="observations.metrics.error" />
        <p v-if="observations.metrics.loading && !observations.metrics.sourceState" class="field-help" role="status">正在读取真实指标…</p>
        <p v-if="observations.metrics.hasMore" class="notice" role="status">仍有历史指标待补拉。{{ polling ? '正在分批读取。' : '请手动刷新或开启自动刷新。' }}</p>
        <p v-if="observations.metrics.dropped" class="notice" role="status">仅展示最近 10,000 条指标记录。任务成功完成后，可从产物包获取完整指标。</p>
        <p v-if="observations.metrics.resetNotice" class="field-help" role="status">指标来源或游标已变化，已清除旧记录并从头重新读取。</p>
        <p v-if="observations.metrics.tailIncomplete" class="notice" role="status">指标尾部存在未完成行，仅展示前面完整的记录。</p>
        <p v-if="observations.metrics.done && !metrics.length" class="field-help">任务已结束，没有可展示的指标记录。</p>
        <LossChart :points="metrics" />
        <p v-if="!supports('/tasks/{task_id}/metrics')" class="field-help">
          指标接口尚未就绪。
        </p></template
      ><template v-else-if="tab === 'logs'"
        ><TaskLogs v-if="supports('/tasks/{task_id}/logs')" :key="selected.id"
          :page="observations.logs.page" :error="observations.logs.error"
          :loading="observations.logs.loading" :task-status="selected.status" />
        <p v-else class="field-help">日志服务尚未就绪。</p></template>
      <pre v-else class="config-snapshot">{{
        JSON.stringify(
          selected.config || {},
          null,
          2,
        )
      }}</pre>
    </div>
    <ErrorNotice :error="downloadError" />
    <p v-if="downloadError?.code === 'DOWNLOAD_BUSY' && downloadError.retryAfter != null" class="field-help" role="status">下载服务正忙，请在 {{ downloadError.retryAfter }} 秒后手动重试。</p>
    <p v-if="downloadState.message" class="field-help" role="status">{{ downloadState.message }}</p>
    <div class="panel-footer">
      <span>{{
        !supports('/tasks/{task_id}/adapter')
          ? "Adapter 下载将在产物接口就绪后开放。"
          : selected.status === "COMPLETED"
          ? "训练已完成，可下载服务端校验通过的产物。"
          : "仅完成的任务可下载 Adapter。"
      }}</span
      ><div class="download-actions"><button v-if="downloading" class="button secondary" @click="downloader.cancel()">取消下载</button><button
        class="button secondary"
        :disabled="
          selected.status !== 'COMPLETED' ||
          !supports('/tasks/{task_id}/adapter') ||
          downloading
        "
        @click="downloader.start(selected)"
      >
        <AppIcon name="download" size="16" />{{
          downloading ? "正在下载…" : "下载 Adapter"
        }}
      </button></div>
    </div>
  </section>
  <dialog ref="renameDialog" class="detail-dialog" aria-labelledby="rename-heading"
    @cancel="saving && $event.preventDefault()" @close="editing = null">
    <form v-if="editing" @submit.prevent="saveName">
      <h2 id="rename-heading">重命名任务</h2>
      <label class="field-label" for="rename-task">任务名称<span>最多 80 个字符</span></label>
      <input id="rename-task" ref="renameInput" v-model="editing.name" type="text" maxlength="80"
        :disabled="saving" :placeholder="editing.id.slice(0, 8)" aria-describedby="rename-hint" autofocus />
      <p id="rename-hint" class="field-help">清空后保存，恢复默认编号 {{ editing.id.slice(0, 8) }}。</p>
      <ErrorNotice :error="renameError" />
      <div class="rename-actions">
        <button type="button" class="button secondary" :disabled="saving" @click="renameDialog.close()">取消</button>
        <button type="submit" class="button primary" :disabled="saving">{{ saving ? "保存中…" : "保存" }}</button>
      </div>
    </form>
  </dialog>
  <div class="status-explainer">
    <span v-for="(state, key) in taskStates" :key="key"
      ><i :class="state.tone" />{{ state.label }} <small>{{ key }}</small></span
    >
  </div>
</template>

<style scoped>
.task-list { container-type: inline-size; }
.toolbar-actions .spinning { animation-delay: 300ms; }
.detail-actions button[aria-busy="true"] { opacity: 1; cursor: progress; }
@container (max-width: 875px) {
  .task-toolbar { grid-template-columns: 1fr auto; gap: 12px; }
  .task-toolbar .toolbar-actions { grid-area: 1 / 2; }
  .task-toolbar .segmented { justify-self: start; }
}
@container (max-width: 530px) {
  .task-toolbar { grid-template-columns: minmax(0, 1fr); }
  .task-toolbar .toolbar-actions { grid-area: auto; justify-self: end; }
  .task-toolbar .segmented { display: grid; grid-template-columns: repeat(3, 1fr); justify-self: stretch; }
  .task-toolbar .segmented button { padding-inline: 4px; }
}
.task-pages { flex-wrap: wrap; }
.page-jump { display: flex; align-items: center; gap: 6px; }
.page-jump input { width: 64px; min-height: 32px; padding: 4px 6px; font-size: 12px; text-align: center; }
.task-row-actions { display: flex; flex-wrap: wrap; gap: 6px 16px; white-space: nowrap; }
.selected-name { display: block; margin-top: 8px; overflow-wrap: anywhere; }
.rename-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 20px; }
.detail-actions { display: flex; flex-wrap: wrap; gap: 8px 16px; margin-bottom: 12px; }
.download-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.task-detail .panel-footer { flex-wrap: wrap; gap: 12px; }
</style>
