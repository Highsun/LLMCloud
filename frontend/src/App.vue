<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { formatDate, loadCompute, refreshWorkspace, resetCompute, supports, workspace } from "./workspace";
import AppIcon from "./components/AppIcon.vue";
import OverviewPanel from "./components/OverviewPanel.vue";
import DatasetPanel from "./components/DatasetPanel.vue";
import TrainingPanel from "./components/TrainingPanel.vue";
import TasksPanel from "./components/TasksPanel.vue";
import InferencePanel from "./components/InferencePanel.vue";
import GuidePanel from "./components/GuidePanel.vue";
import AccountPanel from "./components/AccountPanel.vue";
import ComputePanel from "./components/ComputePanel.vue";

const props = defineProps({ account: { type: Object, default: null } });
const emit = defineEmits(["account-updated"]);

const pages = [
  {
    id: "overview",
    label: "工作台总览",
    icon: "grid",
    component: OverviewPanel,
  },
  { id: "datasets", label: "数据集", icon: "data", component: DatasetPanel },
  {
    id: "training",
    label: "配置微调",
    icon: "sliders",
    component: TrainingPanel,
  },
  { id: "tasks", label: "训练任务", icon: "activity", component: TasksPanel },
  {
    id: "inference",
    label: "推理实验室",
    icon: "chat",
    component: InferencePanel,
  },
  { id: "guide", label: "使用指南", icon: "book", component: GuidePanel },
];
const current = ref("overview");
const navOpen = ref(false);
const main = ref(null);
const mobileMenu = ref(null);
const nav = ref(null);
const accountPage = { id: "account", label: "用户中心" };
const computePage = { id: "compute", label: "GPU 算力", component: ComputePanel };
const showCompute = computed(() => Boolean(props.account && supports("/compute/nodes")));
let computeTimer;
const displayName = computed(() => props.account?.display_name || props.account?.username);
const avatar = computed(() => Array.from(displayName.value || "研")[0].toUpperCase());
const page = computed(
  () => current.value === "account" && props.account
    ? accountPage
    : current.value === "compute" && showCompute.value
      ? computePage
      : pages.find((item) => item.id === current.value) || pages[0],
);
const connectionLabel = computed(() => workspace.health ? "API 在线" : workspace.checking ? "连接中" : "API 未连接");

function navigate(focus = true) {
  const hash = window.location.hash.slice(1);
  const isAccount = hash === accountPage.id && props.account;
  current.value = isAccount || (hash === "compute" && showCompute.value) || pages.some((item) => item.id === hash) ? hash : "overview";
  navOpen.value = false;
  document.title = `${page.value.label} · LLMCloud`;
  if (focus)
    nextTick(() => {
      main.value?.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    });
}
function hashChanged() {
  navigate();
}
async function toggleNavigation() {
  navOpen.value = !navOpen.value;
  await nextTick();
  if (navOpen.value) {
    const target = nav.value?.querySelector('[aria-current="page"]') || nav.value?.querySelector('a');
    target?.focus({ preventScroll: true });
  } else {
    mobileMenu.value?.focus();
  }
}
onMounted(() => {
  navigate(false);
  window.addEventListener("hashchange", hashChanged);
  refreshWorkspace();
  computeTimer = window.setInterval(() => {
    if (showCompute.value && !document.hidden) loadCompute();
  }, 8000);
});
watch(showCompute, () => {
  if (window.location.hash === "#compute") navigate(false);
});
onBeforeUnmount(() => {
  window.removeEventListener("hashchange", hashChanged);
  window.clearInterval(computeTimer);
  resetCompute();
});
</script>

<template>
  <a class="skip-link" href="#workspace-main" @click.prevent="main?.focus()">跳转到主要内容</a>
  <div class="app-shell" @keydown.esc="navOpen && toggleNavigation()">
    <div v-if="navOpen" class="nav-backdrop" @click="toggleNavigation" aria-hidden="true" />
    <header class="topbar">
      <div class="topbar-brand">
        <button ref="mobileMenu" class="icon-button mobile-menu" aria-label="切换导航菜单"
          aria-controls="main-navigation" :aria-expanded="navOpen" @click="toggleNavigation">
          <AppIcon :name="navOpen ? 'close' : 'menu'" size="19" />
        </button>
        <a class="brand" href="#overview" aria-label="LLMCloud 首页"
          @click="current === 'overview' && navOpen && toggleNavigation()">
          <span class="brand-symbol"><AppIcon name="cloud" size="19" /></span>
          <span>LLMCloud</span>
        </a>
      </div>
      <div class="topbar-actions">
        <button class="connection-control" :disabled="workspace.checking"
          aria-label="刷新服务状态" :aria-description="connectionLabel" :title="`${connectionLabel} · 刷新服务状态`"
          @click="refreshWorkspace">
          <span class="status-dot" :class="workspace.health ? 'green' : 'muted-dot'" aria-hidden="true" />
          <span class="connection-control-label">{{ connectionLabel }}</span>
          <AppIcon name="refresh" size="13" :class="{ spinning: workspace.checking }" />
        </button>
        <div v-if="account" class="auth-account">
          <a href="#account" class="profile-link" aria-label="打开用户中心"
            :aria-current="current === 'account' ? 'page' : undefined"
            @click="current === 'account' && navOpen && toggleNavigation()">
            <span class="user-avatar">{{ avatar }}</span>
            <span class="profile-name">
              <strong>{{ displayName }}</strong>
              <small v-if="displayName !== account.username">{{ account.username }}</small>
            </span>
          </a>
          <slot name="account-actions" />
        </div>
      </div>
    </header>
    <div class="app-layout">
      <nav id="main-navigation" ref="nav" class="workspace-nav" :class="{ 'is-open': navOpen }" aria-label="主导航">
        <div class="nav-group">
          <p class="nav-label">工作区</p>
          <a v-for="item in pages.slice(0, 5)" :key="item.id" :href="`#${item.id}`"
            :aria-current="current === item.id ? 'page' : undefined"
            @click="current === item.id && navOpen && toggleNavigation()">
            <AppIcon :name="item.icon" size="17" /><span>{{ item.label }}</span>
          </a>
        </div>
        <div class="nav-group">
          <p class="nav-label">偏好与帮助</p>
          <a v-if="showCompute" href="#compute" :aria-current="current === 'compute' ? 'page' : undefined"
            @click="current === 'compute' && navOpen && toggleNavigation()">
            <AppIcon name="chip" size="17" />GPU 算力
          </a>
          <a v-if="account" href="#account" :aria-current="current === 'account' ? 'page' : undefined"
            @click="current === 'account' && navOpen && toggleNavigation()">
            <AppIcon name="user" size="17" />用户中心
          </a>
          <a href="#guide" :aria-current="current === 'guide' ? 'page' : undefined"
            @click="current === 'guide' && navOpen && toggleNavigation()">
            <AppIcon name="book" size="17" />使用指南
          </a>
          <a href="https://github.com/Highsun/LLMCloud" target="_blank" rel="noopener noreferrer">
            <AppIcon name="external" size="17" />项目仓库
          </a>
        </div>
      </nav>
      <main id="workspace-main" ref="main" tabindex="-1" class="main-content">
        <div v-if="!workspace.health && !workspace.checking && workspace.checkedAt"
          class="connection-banner" role="status">
          <AppIcon name="info" size="17" /><span>后端尚未连接，仍可浏览工作台、准备数据和配置参数。</span>
          <button class="text-button" @click="refreshWorkspace">重新连接<AppIcon name="arrow" size="14" /></button>
        </div>
        <div v-if="workspace.health && workspace.discoveryError && !workspace.checking"
          class="connection-banner" role="status">
          <AppIcon name="info" size="17" />
          <span>服务能力检查未完成，上传与提交暂不可用。</span>
          <button class="text-button" @click="refreshWorkspace">刷新重试</button>
        </div>
        <KeepAlive :include="['DatasetPanel', 'TrainingPanel', 'InferencePanel']">
          <component v-if="page.id !== 'account'" :is="page.component" :key="page.id" />
        </KeepAlive>
        <AccountPanel v-if="page.id === 'account'" :account="account" @updated="emit('account-updated', $event)" />
        <footer v-if="workspace.checkedAt" class="page-footer">上次服务检查 {{ formatDate(workspace.checkedAt) }}</footer>
      </main>
    </div>
  </div>
</template>
