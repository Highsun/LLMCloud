<script setup>
import { computed, onBeforeUnmount, ref } from "vue";
import { request } from "../api";
import { formatDate, loadCompute, supports, workspace } from "../workspace";
import ErrorNotice from "./ErrorNotice.vue";
import PlatformAccessPanel from "./PlatformAccessPanel.vue";

const kind = ref("personal");
const name = ref("");
const grant = ref(null);
const rotated = ref(null);
const error = ref(null);
const busy = ref(false);
const copyFeedback = ref("");
const reconcile = ref(null);
const confirmed = ref(false);
const status = computed(() => workspace.compute);
const linuxCommand = /^https:\/\/[a-z0-9.[\]:-]+$/i.test(window.location.origin)
  ? `bash scripts/start_compute_agent.sh connect '${window.location.origin}'`
  : "";
let expiry;
let alive = true;

async function act(operation) {
  if (busy.value) return;
  busy.value = true;
  error.value = null;
  try { await operation(); }
  catch (reason) { if (alive) error.value = reason; }
  finally { busy.value = false; }
}

function issue() {
  return act(async () => {
    const response = await request("/compute/enrollments", { method: "POST", body: { kind: kind.value, name: name.value.trim() } });
    if (!alive) return;
    copyFeedback.value = "";
    window.clearTimeout(expiry);
    grant.value = response;
    expiry = window.setTimeout(() => { grant.value = null; }, Math.max(0, response.expires_at * 1000 - Date.now()));
    name.value = "";
  });
}

async function copy(text, label) {
  try {
    await navigator.clipboard.writeText(text);
    copyFeedback.value = `已复制${label}。`;
  } catch {
    copyFeedback.value = `请选中${label}后手动复制。`;
  }
}

function change(node, body) {
  return act(async () => {
    const response = await request(`/compute/nodes/${node.id}`, { method: "PATCH", body });
    if (!alive) return;
    if (response.token) rotated.value = response;
    reconcile.value = null;
    confirmed.value = false;
    await loadCompute();
  });
}

function chooseReconciliation(node) {
  reconcile.value = node;
  confirmed.value = false;
}

onBeforeUnmount(() => { alive = false; window.clearTimeout(expiry); });
</script>

<template>
  <div class="page-heading">
    <div>
      <h1>GPU 算力</h1>
      <p>绑定 GPU，查看模型缓存、排队和接单状态。</p>
    </div>
    <button class="button secondary" :disabled="workspace.computeLoading" @click="loadCompute">刷新节点</button>
  </div>
  <ErrorNotice :error="workspace.computeError" />
  <ErrorNotice :error="error" />
  <div v-if="status" class="stack">
    <p v-if="status.central_storage_ready === false" class="notice" role="status">中央归档盘空间不足，暂停领取新的训练。</p>
    <section class="panel">
      <div class="section-heading"><h2>绑定节点</h2></div>
      <form class="form-grid" @submit.prevent="issue">
        <div>
          <label class="field-label" for="gpu-name">节点名称</label>
          <input id="gpu-name" v-model="name" maxlength="80" required :disabled="busy" />
        </div>
        <div v-if="status.admin">
          <label class="field-label" for="gpu-kind">节点类型</label>
          <select id="gpu-kind" v-model="kind" :disabled="busy">
            <option value="personal">个人节点</option>
            <option value="platform">平台节点</option>
          </select>
        </div>
        <div><button class="button primary" type="submit" :disabled="busy || !name.trim()">生成一次性绑定码</button></div>
      </form>
      <div v-if="linuxCommand" class="notice">
        <div>
          <p>在已准备好模型的 GPU 主机上，进入 LLMCloud 目录运行接入命令。首次连接时，按终端提示输入绑定码。</p>
          <code class="mono">{{ linuxCommand }}</code>
          <div class="detail-actions">
            <button type="button" class="button secondary" @click="copy(linuxCommand, '接入命令')">复制接入命令</button>
          </div>
        </div>
      </div>
      <div v-if="grant" class="notice" role="status">
        <div>
          <p>在 GPU 主机的绑定提示中粘贴此码。</p>
          <code class="mono">{{ grant.code }}</code>
          <p class="field-help">有效期至 {{ formatDate(grant.expires_at * 1000) }}，仅可使用一次。</p>
          <div class="detail-actions">
            <button type="button" class="button secondary" @click="copy(grant.code, '绑定码')">复制绑定码</button>
            <button type="button" class="text-button" @click="grant = null">隐藏绑定码</button>
          </div>
        </div>
      </div>
      <p v-if="copyFeedback" class="field-help" role="status">{{ copyFeedback }}</p>
      <div v-if="rotated" class="notice" role="status">
        <div>
          <p>请在 Agent 已停止时，用以下凭据替换其私有凭据文件，然后重新启动。</p>
          <pre>{{ JSON.stringify(rotated, null, 2) }}</pre>
          <button class="text-button" @click="rotated = null">隐藏凭据</button>
        </div>
      </div>
    </section>

    <section class="panel">
      <div class="section-heading">
        <h2>我的 GPU</h2>
        <span class="subtle">排队 {{ status.account_queued }} / {{ status.account_queue_limit }} · 执行 {{ status.account_running }} / {{ status.account_running_limit }}</span>
      </div>
      <p v-if="!status.nodes.some((node) => node.kind === 'personal')" class="field-help">尚未绑定个人节点。</p>
      <article v-for="node in status.nodes.filter((item) => item.kind === 'personal')" :key="node.id" class="compute-node">
        <h3>{{ node.name }}</h3>
        <p>{{ node.online ? '在线' : '离线' }} · {{ node.accepting ? '接单中' : '已停止接单' }} · {{ node.inventory?.gpu || '等待 GPU 检查' }}</p>
        <p class="field-help">最后心跳 {{ formatDate(node.last_seen ? node.last_seen * 1000 : null) }}</p>
        <p v-if="node.inventory?.models.length" class="field-help">已校验模型 {{ node.inventory.models.map((model) => model.model_id.split('/').at(-1)).join('、') }}</p>
        <p v-if="node.active_task_id" class="field-help mono">当前任务 {{ node.active_task_id }} · 执行 {{ node.active_execution_id }} · 节点 {{ node.id }}</p>
        <div class="detail-actions">
          <button class="button secondary" :disabled="busy" @click="change(node, { accepting: !node.accepting })">{{ node.accepting ? '停止接单' : '开放接单' }}</button>
          <button class="button secondary" :disabled="busy || !node.can_release" @click="change(node, { rotate: true })">轮换凭据</button>
          <button class="button secondary" :disabled="busy || !node.can_release" @click="change(node, { revoke: true })">解绑</button>
        </div>
      </article>
    </section>

    <section v-if="status.admin" class="panel">
      <div class="section-heading">
        <h2>平台节点管理</h2>
        <span class="subtle">等待任务 {{ status.platform_queued }} / {{ status.queue_limit }}</span>
      </div>
      <p v-if="!status.nodes.some((node) => node.kind === 'platform')" class="field-help">尚未绑定平台节点。</p>
      <article v-for="node in status.nodes.filter((item) => item.kind === 'platform')" :key="node.id" class="compute-node">
        <h3>{{ node.name }}</h3>
        <p>{{ node.online ? '在线' : '离线' }} · {{ node.accepting ? '接单中' : '已停止接单' }} · {{ node.inventory?.gpu || '等待 GPU 检查' }} {{ node.inventory?.memory_mib || '' }}{{ node.inventory?.memory_mib ? ' MiB' : '' }}</p>
        <p class="field-help">最后心跳 {{ formatDate(node.last_seen ? node.last_seen * 1000 : null) }} · {{ node.compatible ? 'Agent 协议与 GPU 检查通过' : '等待兼容 Agent 和可用 GPU' }}</p>
        <ul v-if="node.inventory?.models.length">
          <li v-for="model in node.inventory.models" :key="`${model.model_id}@${model.revision}`">{{ model.model_id }} <code>{{ model.revision }}</code></li>
        </ul>
        <p v-else class="field-help">尚无已验证模型缓存。</p>
        <p v-if="node.active_execution_id" class="field-help mono">当前任务 {{ node.active_task_id }} · 执行 {{ node.active_execution_id }}</p>
        <p v-if="node.can_release" class="notice success-notice" role="status">可以关机或释放。请在 AutoDL 控制台操作。</p>
        <div class="detail-actions">
          <button class="button secondary" :disabled="busy" @click="change(node, { accepting: !node.accepting })">{{ node.accepting ? '停止接单' : '开放接单' }}</button>
          <button class="button secondary" :disabled="busy || !node.can_release" @click="change(node, { rotate: true })">轮换凭据</button>
          <button class="button secondary" :disabled="busy || !node.can_release" @click="change(node, { revoke: true })">撤销节点</button>
          <button v-if="node.active_execution_id && !node.online && !node.accepting" class="button secondary"
            :disabled="busy" @click="chooseReconciliation(node)">对账离线执行</button>
        </div>
        <div v-if="reconcile?.id === node.id" class="notice">
          <div>
            <label><input v-model="confirmed" type="checkbox" /> 我已确认该节点的 GPU 进程停止，且没有可恢复的产物。</label>
            <button class="button secondary" :disabled="busy || !confirmed" @click="change(node, { stopped_execution_id: reconcile.active_execution_id })">结束指定执行</button>
          </div>
        </div>
      </article>
    </section>
    <PlatformAccessPanel v-if="status.admin && supports('/compute/platform-users')" />
  </div>
</template>
