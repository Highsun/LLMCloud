<script setup>
import { computed, reactive, ref, watch } from "vue";
import { ApiError, saveFile } from "../api";
import {
  configFields,
  defaultConfig,
  validateConfig,
} from "../training-config";
import { loadDatasets, loadTasks, submissionState, taskSubmission, supports, workspace } from "../workspace";
import AppIcon from "./AppIcon.vue";
import ComputeTargetSelect from "./ComputeTargetSelect.vue";
import { computeAvailable, computeTarget } from "../compute";
import ErrorNotice from "./ErrorNotice.vue";

const restored = submissionState.intent?.payload;
const config = reactive({ ...structuredClone(defaultConfig), ...restored?.config });
const taskName = ref(restored?.name || "");
const canName = computed(() => supports("/tasks/{task_id}", "patch"));
const datasetId = ref(restored?.dataset_id || "");
const modelId = ref(restored?.base_model || "");
const target = ref(restored?.compute_target?.node_id || restored?.compute_target?.kind || "");
const remote = computed(() => supports("/compute/nodes"));
const models = computed(() => workspace.models.filter((model) => model.enabled !== false));
const selectedModel = computed(() => models.value.find((model) => model.id === modelId.value));
watch(models, (items) => {
  if (!modelId.value) modelId.value = (items.find((model) => model.default) || items[0])?.id || "";
}, { immediate: true });
watch(() => workspace.compute?.platform_allowed, (allowed) => {
  if (!target.value && allowed) target.value = "platform";
}, { immediate: true });
const match = computed(() => {
  if (!remote.value || !selectedModel.value || !target.value || !workspace.compute) return "";
  const model = selectedModel.value;
  const node = workspace.compute.nodes.find((item) => item.id === target.value);
  const online = target.value === "platform" ? workspace.compute.platform_online : node?.online;
  const caches = target.value === "platform" ? workspace.compute.platform_ready : node?.inventory?.models;
  const matches = caches?.some((cache) => cache.model_id === model.id && cache.revision === model.revision &&
    (!model.template_sha256 || cache.template_sha256 === model.template_sha256));
  if (node?.inventory?.memory_mib && node.inventory.memory_mib < model.min_gpu_memory_mib)
    return "节点显存低于该模型的要求。";
  if (node?.inventory?.precisions?.length && !node.inventory.precisions.includes(model.precision))
    return "节点不支持此训练精度。";
  if (!online || (node && !node.accepting)) return "提交后等待 GPU 上线或开放接单。";
  return matches ? "节点已校验此模型版本。" : "提交后等待节点准备此模型版本。";
});
const modulesText = ref((restored?.config.target_modules || defaultConfig.target_modules).join(", "));
const submitting = computed(() => submissionState.busy);
const locked = computed(() => submitting.value || submissionState.intent?.status === "uncertain");
const error = ref(null);
const feedback = ref("");
const modules = computed(() => [
  ...new Set(modulesText.value.split(/[,，\s]+/).filter(Boolean)),
]);
const payload = computed(() => ({
  ...(canName.value && taskName.value.trim() ? { name: taskName.value.trim() } : {}),
  dataset_id: datasetId.value,
  base_model: modelId.value || "Qwen/Qwen2.5-0.5B-Instruct",
  ...(remote.value && target.value ? { compute_target: computeTarget(target.value) } : {}),
  config: { ...config, target_modules: modules.value },
}));
const effectiveBatch = computed(
  () =>
    Number(config.per_device_train_batch_size) *
      Number(config.gradient_accumulation_steps) || "—",
);
const modelAllowed = computed(() =>
  workspace.models.some((model) => model.id === payload.value.base_model),
);
const canSubmit = computed(
  () =>
    supports("/tasks", "post") &&
    Boolean(datasetId.value) &&
    modelAllowed.value && (!remote.value || computeAvailable(target.value, workspace.compute)),
);
function reset() {
  if (locked.value) return;
  Object.assign(config, structuredClone(defaultConfig));
  modulesText.value = "q_proj, v_proj";
  error.value = null;
  feedback.value = "已恢复推荐参数。";
}
function validate() {
  const errors = validateConfig(payload.value.config);
  const model = selectedModel.value;
  if (remote.value && model) {
    if (config.max_seq_length > model.max_seq_length) errors.push(`当前模型的序列长度上限为 ${model.max_seq_length}。`);
    if (config.per_device_train_batch_size > model.max_batch) errors.push(`当前模型的批次上限为 ${model.max_batch}。`);
  }
  if (errors.length) {
    error.value = new ApiError(errors.join(" "));
    return false;
  }
  return true;
}
function exportConfig() {
  error.value = null;
  if (!validate()) return;
  saveFile(
    JSON.stringify(payload.value, null, 2),
    "llmcloud-training-draft.json",
  );
  feedback.value = "配置草稿已导出；尚未提交训练任务。";
}
function prepareNewTask() {
  taskSubmission.newTask();
  taskName.value = "";
}
async function submit() {
  error.value = null;
  feedback.value = "";
  if (!canSubmit.value || submitting.value || !validate()) return;
  await taskSubmission.submit(payload.value);
  if (submissionState.intent?.taskId) await loadTasks();
}
</script>

<template>
  <div class="page-heading">
    <div>
      <h1>配置微调</h1>
      <p>选择数据集，设置 LoRA 参数后提交训练。</p>
    </div>
    <span class="badge blue"
      ><AppIcon name="layers" size="14" />LoRA · 参数高效微调</span
    >
  </div>
  <form class="training-layout" @submit.prevent="submit">
    <div class="stack">
      <section class="panel">
        <div class="section-heading">
          <h2><span class="step-number">01</span>模型与数据</h2>
          <span class="subtle">训练输入</span>
        </div>
        <template v-if="canName">
          <label class="field-label" for="task-name">
            {{ submissionState.intent?.taskId ? "提交时的任务名称" : "任务名称" }}
            <span v-if="!submissionState.intent">选填，最多 80 个字符</span>
          </label>
          <input id="task-name" v-model="taskName" type="text" maxlength="80"
            :disabled="locked || !!submissionState.intent" placeholder="留空时使用任务编号" />
        </template>
        <label class="field-label" for="base-model">基础模型</label
        ><select id="base-model" v-model="modelId" :disabled="locked || models.length < 2">
          <option v-if="!models.length" value="">Qwen2.5-0.5B-Instruct</option>
          <option v-for="model in models" :key="model.id" :value="model.id">{{ model.name }}</option>
        </select>
        <p v-if="selectedModel?.revision" class="field-help mono">版本 {{ selectedModel.revision }}</p>
        <template v-if="remote">
          <ComputeTargetSelect id="training-compute" v-model="target" :disabled="locked" />
          <p v-if="match" class="field-help" role="status">{{ match }}</p>
          <p v-if="target" class="field-help">训练数据将发送到{{ target === 'platform' ? '平台 GPU' : '所选个人 GPU' }}。</p>
          <p v-if="workspace.compute" class="field-help">排队 {{ workspace.compute.account_queued }} / {{ workspace.compute.account_queue_limit }} · 执行 {{ workspace.compute.account_running }} / {{ workspace.compute.account_running_limit }}</p>
          <a href="#compute">管理 GPU</a>
          <ErrorNotice :error="workspace.computeError" />
        </template>
        <ErrorNotice :error="workspace.modelError" /><label
          class="field-label"
          for="training-dataset"
          >训练数据集</label
        ><select
          id="training-dataset"
          v-model="datasetId"
          :disabled="!workspace.datasets || locked"
        >
          <option value="">
            {{
              workspace.datasets?.items.length
                ? "请选择数据集"
                : "暂无可用数据集，请先上传"
            }}
          </option>
          <option v-if="datasetId && !workspace.datasets?.items.some((item) => item.id === datasetId)" :value="datasetId">已选数据集 · {{ datasetId.slice(0, 8) }}（不在当前页）</option>
          <option
            v-for="dataset in workspace.datasets?.items || []"
            :key="dataset.id"
            :value="dataset.id"
          >
            {{ dataset.name }} · {{ dataset.row_count }} 条
          </option>
        </select>
        <div class="field-help flex-between">
          <span>仅使用后端已保存的数据。</span
          ><a href="#datasets">管理数据集 ↗</a>
        </div>
        <div
          v-if="workspace.datasets && workspace.datasets.total_pages > 1"
          class="pagination"
        >
          <span
            >第 {{ workspace.datasetPage }} /
            {{ workspace.datasets.total_pages }} 页</span
          >
          <div>
            <button
              class="text-button"
              type="button"
              :disabled="workspace.datasetPage <= 1 || workspace.datasetLoading"
              @click="loadDatasets(workspace.datasetPage - 1)"
            >
              上一页</button
            ><button
              class="text-button"
              type="button"
              :disabled="
                workspace.datasetPage >= workspace.datasets.total_pages ||
                workspace.datasetLoading
              "
              @click="loadDatasets(workspace.datasetPage + 1)"
            >
              下一页
            </button>
          </div>
        </div>
      </section>
      <section class="panel">
        <div class="section-heading">
          <h2><span class="step-number">02</span>LoRA 配置</h2>
          <button class="text-button" type="button" :disabled="locked" @click="reset">
            恢复推荐参数
          </button>
        </div>
        <div class="form-grid three">
          <div
            v-for="field in configFields.filter(
              (item) => item.group === 'lora',
            )"
            :key="field.key"
          >
            <label class="field-label" :for="field.key">{{ field.label }}</label
            ><input
              :id="field.key"
              v-model.number="config[field.key]"
              type="number"
              :min="field.min"
              :max="field.max"
              :step="field.step"
              required
              :disabled="locked"
            /><small class="field-help">{{ field.hint }}</small>
          </div>
        </div>
        <label class="field-label" for="target-modules">目标模块</label
        ><input
          id="target-modules"
          v-model="modulesText"
          placeholder="q_proj, v_proj"
          :disabled="locked"
          required
        />
        <p class="field-help">
          用逗号分隔；默认训练注意力层 q_proj 与 v_proj。
        </p>
      </section>
      <section class="panel">
        <div class="section-heading">
          <h2><span class="step-number">03</span>训练超参数</h2>
          <span class="subtle">单 GPU 运行</span>
        </div>
        <div class="form-grid three">
          <div
            v-for="field in configFields.filter(
              (item) => item.group === 'train',
            )"
            :key="field.key"
          >
            <label class="field-label" :for="field.key">{{ field.label }}</label
            ><input
              :id="field.key"
              v-model.number="config[field.key]"
              type="number"
              :min="field.min"
              :max="field.max"
              :step="field.step"
              required
              :disabled="locked"
            /><small class="field-help">{{ field.hint }}</small>
          </div>
        </div>
      </section>
    </div>
    <aside class="stack">
      <section class="panel summary-panel">
        <h2>实验摘要</h2>
        <h3>{{ selectedModel?.name || 'Qwen2.5-0.5B-Instruct' }}</h3>
        <p class="muted">普通 LoRA · 单 GPU</p>
        <dl class="summary-list">
          <div>
            <dt>LoRA Rank / Alpha</dt>
            <dd>{{ config.lora_r }} / {{ config.lora_alpha }}</dd>
          </div>
          <div>
            <dt>有效批次大小</dt>
            <dd>{{ effectiveBatch }}</dd>
          </div>
          <div>
            <dt>序列长度</dt>
            <dd>{{ config.max_seq_length }}</dd>
          </div>
          <div>
            <dt>训练轮数</dt>
            <dd>{{ config.num_train_epochs }}</dd>
          </div>
          <div>
            <dt>目标模块</dt>
            <dd>{{ modules.join(", ") || "未选择" }}</dd>
          </div>
        </dl>
        <ErrorNotice :error="error" />
        <ErrorNotice :error="submissionState.error" />
        <div v-if="submissionState.intent" class="notice" role="status">
          <div>
            <strong>{{ submissionState.intent.status === 'accepted' ? '任务已提交' : submissionState.intent.taskId ? '任务已保存，请查询实际状态' : '提交结果待确认' }}</strong>
            <p v-if="submissionState.intent.taskId" class="mono">{{ submissionState.intent.taskId }}</p>
            <p v-else>请保留本次提交。确认原提交会使用相同配置和去重键，不会重新派发已保存的任务。</p>
            <small class="mono">去重键：{{ submissionState.intent.key }}</small>
            <div class="submission-actions">
              <a v-if="submissionState.intent.taskId" class="button secondary" href="#tasks">查看原任务</a>
              <button v-else class="button secondary" type="button" :disabled="submitting || !supports('/tasks', 'post')" @click="taskSubmission.confirm()">确认原提交</button>
              <button class="button secondary" type="button" :disabled="submitting" @click="prepareNewTask">{{ submissionState.intent.status === 'uncertain' ? '放弃跟踪并准备新任务（可能重复）' : '准备新的训练任务' }}</button>
            </div>
          </div>
        </div>
        <p v-if="submissionState.storageWarning" class="field-help" role="status">浏览器无法保存提交记录，请在刷新或关闭前记下任务编号和去重键。</p>
        <p v-if="feedback" class="notice success-notice" role="status">
          {{ feedback }}
        </p>
        <button
          class="button primary full-width"
          type="submit"
          :disabled="!canSubmit || submitting || Boolean(submissionState.intent)"
        >
          <AppIcon name="plus" />{{
            submitting ? "正在提交…" : "提交训练任务"
          }}</button
        ><button
          class="button secondary full-width"
          type="button"
          @click="exportConfig"
        >
          <AppIcon name="download" />导出配置草稿
        </button>
        <p class="field-help">
          {{
            !supports("/tasks", "post")
              ? "任务服务尚未就绪，可先编辑并导出参数。"
              : !datasetId
                ? "选择数据集后即可提交。"
                : !modelAllowed
                  ? "等待模型目录确认可用模型。"
                  : remote ? "提交后由所选 GPU 排队执行。" : "提交后由 GPU Worker 排队执行。"
          }}
        </p>
      </section>
      <div class="quiet-note">
        <AppIcon name="info" />
        <div>
          <strong>以小规模实验验证流程</strong>
          <p>
            推荐参数是实验起点，显存占用与训练效果需要实测。训练和推理共用单
            GPU，串行执行。
          </p>
        </div>
      </div>
      <details class="panel code-details">
        <summary>查看请求配置</summary>
        <pre>{{ JSON.stringify(payload, null, 2) }}</pre>
      </details>
    </aside>
  </form>
</template>
