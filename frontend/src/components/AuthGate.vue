<script setup>
import { onBeforeUnmount, onMounted, ref } from "vue";
import App from "../App.vue";
import AppIcon from "./AppIcon.vue";
import { baseUrl } from "../api";

const checking = ref(true), enabled = ref(false), user = ref(null);
const mode = ref("login"), username = ref(""), password = ref("");
const adminRegistration = ref(false), accountType = ref("user"), adminCode = ref("");
const showPassword = ref(false);
const pending = ref(false), error = ref("");
async function authRequest(path, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch(`${baseUrl}/auth/${path}`, {
      credentials: "include", signal: controller.signal,
      ...options,
    });
    const data = response.status === 204 ? null : await response.json().catch(() => null);
    if (!response.ok) {
      const cause = new Error(data?.error?.message || "账户操作失败，请重试。");
      cause.status = response.status; throw cause;
    }
    return data;
  } finally { clearTimeout(timer); }
}
async function check() {
  checking.value = true; error.value = "";
  try {
    const config = await authRequest("config");
    enabled.value = config.enabled === true;
    adminRegistration.value = config.admin_registration_enabled === true;
    if (!adminRegistration.value) { accountType.value = "user"; adminCode.value = ""; }
    if (enabled.value) {
      try {
        user.value = await authRequest("me");
        try {
          if (sessionStorage.getItem("llmcloud:account-id") !== user.value.id) {
            rememberAccount(user.value.id); window.location.reload(); return;
          }
        } catch { /* Account data is still isolated by the API. */ }
      }
      catch (cause) {
        user.value = null;
        if (cause.status !== 401) error.value = "账户服务暂时不可用，请稍后重新检查连接。";
      }
    }
  } catch (cause) {
    if (cause.status === 404) { enabled.value = false; return; }
    // A missing account endpoint is compatible with the historical demo API.
    // Only an explicit enabled=true response activates authentication here;
    // resource endpoints remain authoritative about access.
    error.value = "无法检查账户服务，请确认后端已启动后重试。";
    enabled.value = true;
  } finally { checking.value = false; }
}
function rememberAccount(id) {
  try { sessionStorage.setItem("llmcloud:account-id", id); } catch { /* Session remains server-owned. */ }
}
function notifyAccountChange() {
  try { localStorage.setItem("llmcloud:account-change", `${Date.now()}:${Math.random()}`); } catch { /* Optional cross-tab notification. */ }
}
function changedInAnotherTab(event) {
  if (event.key === "llmcloud:account-change") window.location.reload();
}
function toggleMode() {
  mode.value = mode.value === "login" ? "register" : "login";
  accountType.value = "user";
  adminCode.value = "";
  error.value = "";
}
async function submit() {
  if (pending.value) return;
  pending.value = true; error.value = "";
  try {
    const credentials = { username: username.value, password: password.value };
    const options = { method: "POST", headers: { "Content-Type": "application/json" } };
    if (mode.value === "register") {
      const registration = adminRegistration.value && accountType.value === "admin"
        ? { ...credentials, admin_code: adminCode.value }
        : credentials;
      await authRequest("register", { ...options, body: JSON.stringify(registration) });
      toggleMode();
    }
    const account = await authRequest("login", { ...options, body: JSON.stringify(credentials) });
    password.value = ""; rememberAccount(account.id); notifyAccountChange();
    window.location.reload();
  } catch (cause) { error.value = cause.message || "连接失败，请重试。"; }
  finally { pending.value = false; }
}
async function logout() {
  if (pending.value) return;
  pending.value = true; error.value = "";
  try {
    await authRequest("logout", { method: "POST" });
    rememberAccount(""); notifyAccountChange(); window.location.reload();
  } catch (cause) { error.value = cause.message || "退出失败，请重试。"; }
  finally { pending.value = false; }
}
function expired() { user.value = null; password.value = ""; error.value = "会话已过期，请重新登录。"; }
onMounted(() => { check(); window.addEventListener("llmcloud:auth-required", expired); window.addEventListener("storage", changedInAnotherTab); });
onBeforeUnmount(() => { window.removeEventListener("llmcloud:auth-required", expired); window.removeEventListener("storage", changedInAnotherTab); });
</script>


<template>
  <main v-if="checking" class="auth-screen" aria-busy="true">
    <p class="loading-state"><span class="loader" />正在检查账户服务…</p>
  </main>
  <main v-else-if="enabled && !user" class="auth-screen">
    <div class="auth-frame">
      <form class="auth-card" @submit.prevent="submit">
        <div class="brand">
          <span class="brand-symbol"><AppIcon name="cloud" size="23" /></span>
          <span>LLMCloud</span>
        </div>
        <div class="auth-heading">
          <h1>{{ mode === 'login' ? '登录工作空间' : '创建账户' }}</h1>
          <p>管理自己的数据集、训练任务和模型产物。</p>
        </div>
        <div v-if="mode === 'register' && adminRegistration" class="auth-field">
          <label for="auth-account-type">账号类型</label>
          <select id="auth-account-type" v-model="accountType" :disabled="pending" @change="adminCode = ''">
            <option value="user">普通用户</option>
            <option value="admin">算力管理员</option>
          </select>
        </div>
        <div class="auth-field">
          <label for="auth-username">用户名</label>
          <input id="auth-username" v-model="username" name="username" autocomplete="username"
            required minlength="3" maxlength="32" pattern="[a-zA-Z0-9_\-]+" :disabled="pending" />
          <small v-if="mode === 'register'">3–32 位英文字母、数字、下划线或连字符，不区分大小写。</small>
        </div>
        <div class="auth-field">
          <div class="password-options">
            <label for="auth-password">密码</label>
            <button type="button" class="text-button" @click="showPassword = !showPassword">{{ showPassword ? '隐藏密码' : '显示密码' }}</button>
          </div>
          <input id="auth-password" v-model="password" :type="showPassword ? 'text' : 'password'" name="password"
            :autocomplete="mode === 'login' ? 'current-password' : 'new-password'" required minlength="12"
            maxlength="128" :disabled="pending" />
          <small v-if="mode === 'register'">12–128 个字符。请使用独立密码。</small>
        </div>
        <div v-if="mode === 'register' && adminRegistration && accountType === 'admin'" class="auth-field">
          <label for="auth-admin-code">管理员注册码</label>
          <input id="auth-admin-code" v-model="adminCode" type="password" inputmode="numeric"
            name="admin_code" autocomplete="off" required minlength="6" maxlength="6" pattern="[0-9]{6}"
            :disabled="pending" />
          <small>请输入服务器签发的六位一次性数字注册码。</small>
        </div>
        <p v-if="error" class="notice error-notice" role="alert">{{ error }}</p>
        <button class="button primary full-width" :disabled="pending">{{ pending ? '正在处理…' : mode === 'login' ? '登录' : '注册并登录' }}</button>
        <div class="auth-links">
          <button type="button" class="text-button" :disabled="pending"
            @click="toggleMode">{{ mode === 'login' ? '没有账户？注册' : '已有账户？登录' }}</button>
          <button type="button" class="text-button" :disabled="pending" @click="check">重新检查连接</button>
        </div>
      </form>
    </div>
  </main>
  <App v-else :key="user?.id || 'demo'" :account="user" @account-updated="user = $event">
    <template #account-actions>
      <button type="button" class="icon-button" aria-label="退出登录" title="退出登录" :disabled="pending" @click="logout">
        <AppIcon name="logout" size="18" />
      </button>
      <span v-if="error" class="session-error" role="alert">{{ error }}</span>
    </template>
  </App>
</template>
