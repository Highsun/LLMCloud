<script setup>
import { computed, onActivated, onBeforeUnmount, onDeactivated, reactive, ref, watch } from "vue";
import { supports, formatDate } from "../workspace";
import { createInference, createInferenceTasks, unicodeLength } from "../inference";
import AppIcon from "./AppIcon.vue";
import EmptyState from "./EmptyState.vue";
import ComputeTargetSelect from "./ComputeTargetSelect.vue";
import { computeTarget } from "../compute";
import ErrorNotice from "./ErrorNotice.vue";

const taskId = ref("");
const prompt = ref("");
const maxTokens = ref(128);
const mode = ref("compare");
const target = ref("");
const remote = computed(() => supports("/compute/nodes"));
const active = ref(false);
const state = reactive({});
const tasks = reactive({});
const inference = createInference({ state });
const taskList = createInferenceTasks({ state: tasks, onMissing(items) {
  if (taskId.value && !items.some((task) => task.id === taskId.value)) taskId.value = "";
} });
const available = computed(() => supports("/inference", "post"));
const taskAvailable = computed(() => supports("/tasks"));
const canGenerate = computed(() => available.value && taskAvailable.value && !tasks.busy &&
  tasks.items.some((task) => task.id === taskId.value) && Boolean(prompt.value.trim()));
const answers = [
  { key: "base", title: "基础模型", icon: "layers" },
  { key: "adapter", title: "LoRA Adapter", icon: "chat" },
];
const questions = [
  "用简洁的语言解释什么是云计算。",
  "异步任务队列如何处理模型训练请求？",
  "LoRA 微调与全量微调有什么区别？",
];
watch([taskId, mode, target], () => inference.cancel(state.busy
  ? "已停止原请求的等待；GPU 可能仍在清理，请稍后再生成。" : ""), { flush: "sync" });
function generate() {
  if (!canGenerate.value) return;
  return inference.start({ task_id: taskId.value, prompt: prompt.value,
    max_new_tokens: maxTokens.value, mode: mode.value,
    ...(remote.value && target.value ? { compute_target: computeTarget(target.value) } : {}) });
}
function loadPage(page = tasks.page) {
  if (!taskAvailable.value || !active.value) return;
  if (page !== tasks.page) taskId.value = "";
  return taskList.load(page);
}
watch(taskAvailable, (value) => { if (value && active.value) loadPage(1); });
onActivated(() => { active.value = true; loadPage(); });
function leave() {
  active.value = false;
  taskList.cancel();
  if (state.busy) inference.cancel("已停止等待；返回页面后可手动重试，GPU 可能仍在清理。");
}
onDeactivated(leave);
onBeforeUnmount(leave);
</script>

<template>
  <div class="page-heading">
    <div>
      <h1>推理实验室</h1>
      <p>用相同问题和生成参数比较基础模型与 LoRA Adapter。</p>
    </div>
    <span class="badge neutral"><AppIcon name="chip" size="14" />共享 GPU · 串行推理</span>
  </div>

  <form class="panel inference-composer" aria-labelledby="composer-title" @submit.prevent="generate">
    <div class="section-heading"><h2 id="composer-title"><AppIcon name="sliders" />推理设置</h2></div>
    <div class="inference-options">
      <div v-if="remote" class="inference-field"><ComputeTargetSelect id="inference-compute" v-model="target" original /></div>
      <div class="inference-field">
        <label class="field-label" for="inference-task">选择 Adapter</label>
        <select id="inference-task" v-model="taskId" :disabled="tasks.busy || !tasks.items.length">
          <option value="">{{ tasks.busy ? "正在读取已完成任务…" : tasks.items.length ? "选择已完成的训练任务" : "暂无已完成的训练任务" }}</option>
          <option v-for="task in tasks.items" :key="task.id" :value="task.id">{{ task.name ? task.name + " · " : "" }}{{ task.id.slice(0, 8) }} · {{ formatDate(task.created_at) }}</option>
        </select>
        <div class="inference-pagination">
          <button type="button" class="text-button" :disabled="tasks.busy || !taskAvailable" @click="loadPage()">刷新任务</button>
          <button type="button" class="text-button" :disabled="tasks.busy || tasks.page <= 1" @click="loadPage(tasks.page - 1)">上一页</button>
          <span>{{ tasks.page }} / {{ tasks.totalPages || 1 }}</span>
          <button type="button" class="text-button" :disabled="tasks.busy || tasks.page >= tasks.totalPages" @click="loadPage(tasks.page + 1)">下一页</button>
        </div>
      </div>
      <div class="inference-field">
        <label class="field-label" for="inference-mode">生成模式</label>
        <select id="inference-mode" v-model="mode">
          <option value="compare">基础模型与 Adapter 对照</option>
          <option value="adapter">仅 Adapter 回答</option>
        </select>
      </div>
      <div class="inference-field">
        <label class="field-label" for="max-tokens">每份回答的最大输出长度</label>
        <div class="input-unit">
          <input id="max-tokens" v-model.number="maxTokens" type="number" min="1" max="256" step="1" required :disabled="state.busy" />
          <span>tokens</span>
        </div>
      </div>
    </div>
    <ErrorNotice :error="tasks.error" />
    <p v-if="!taskAvailable" class="field-help">任务查询服务尚未就绪，请刷新服务状态。</p>

    <div class="prompt-field">
      <div class="flex-between">
        <label class="field-label" for="prompt">测试提示词</label>
        <span class="muted">{{ unicodeLength(prompt) }} / 8192 字符</span>
      </div>
      <textarea id="prompt" v-model="prompt" rows="3" placeholder="输入你想测试的问题…" required :disabled="state.busy" />
      <div class="prompt-toolbar">
        <div class="prompt-suggestions" aria-label="示例问题">
          <button type="button" v-for="question in questions" :key="question" :disabled="state.busy" @click="prompt = question">
            {{ question }}
          </button>
        </div>
        <div class="inference-submit">
          <button v-if="state.busy" type="button" class="text-button" @click="inference.cancel('已停止等待；GPU 可能仍在清理，请稍后手动重试。')">停止等待</button>
          <button class="button primary" type="submit" :disabled="!canGenerate || state.busy">
            <AppIcon :name="state.busy ? 'clock' : 'chat'" size="17" />{{ state.busy ? "正在生成回答…" : state.error ? "重新生成" : "生成回答" }}
          </button>
        </div>
      </div>
    </div>

    <ErrorNotice :error="state.error" />
    <p v-if="state.message" class="field-help" role="status">{{ state.message }}</p>
    <p v-if="state.busy" class="field-help">等待最多 120 秒。切换任务或模式会停止本次等待；停止等待后 GPU 可能仍在清理。</p>
    <p v-if="!available" class="field-help">推理服务尚未就绪，可以先准备测试问题。</p>
  </form>

  <section class="inference-results" aria-labelledby="results-title">
    <div class="section-heading"><h2 id="results-title">{{ mode === 'compare' ? '回答对照' : '模型回答' }}</h2></div>
    <div class="inference-answers" aria-live="polite" :aria-busy="state.busy">
      <div v-if="state.result" class="result-context">
        <p>{{ state.result.prompt }}</p>
        <small>
          {{ state.result.base_model }} · 输入 {{ state.result.input_tokens }} tokens · 每份最多 {{ state.result.max_new_tokens }} tokens
        </small>
        <small class="mono inference-id">任务 {{ state.result.task_id }} · revision {{ state.result.model_revision }}</small>
      </div>
      <article v-for="answer in answers" :key="answer.key" class="panel response-panel" :data-answer="answer.key">
        <div class="section-heading">
          <h3><AppIcon :name="answer.icon" size="19" />{{ answer.title }}</h3>
          <span v-if="state.result?.[answer.key]" class="badge neutral">{{ state.result[answer.key].generated_tokens }} tokens</span>
        </div>
        <div v-if="state.busy && (answer.key === 'adapter' || mode === 'compare')" class="loading-state" role="status">
          <span class="loader" />等待模型生成，完成后展示本次{{ mode === 'compare' ? '两份' : '' }}回答…
        </div>
        <div v-else-if="state.result?.[answer.key]" class="model-output">{{ state.result[answer.key].generated_text || '本次未生成文本。' }}</div>
        <p v-else class="answer-placeholder">
          {{ answer.key === 'base' && mode === 'adapter' ? '仅 Adapter 模式不生成基础模型回答。' : '提交测试提示词后，回答将显示在这里。' }}
        </p>
      </article>
    </div>
  </section>
</template>
