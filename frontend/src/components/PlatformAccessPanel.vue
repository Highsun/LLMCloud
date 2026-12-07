<script setup>
import { onMounted, ref } from "vue";
import { request } from "../api";
import ErrorNotice from "./ErrorNotice.vue";

const pageSize = 20;
const filter = ref("");
const username = ref("");
const offset = ref(0);
const page = ref(null);
const busy = ref(false);
const error = ref(null);
const feedback = ref("");

async function act(operation) {
  if (busy.value) return;
  busy.value = true;
  error.value = null;
  feedback.value = "";
  try {
    await operation();
  } catch (reason) {
    error.value = reason;
  } finally {
    busy.value = false;
  }
}

function load(nextOffset = 0, nextUsername = username.value) {
  return act(async () => {
    const params = new URLSearchParams({ username: nextUsername, offset: nextOffset, limit: pageSize });
    page.value = await request(`/compute/platform-users?${params}`);
    offset.value = nextOffset;
    username.value = nextUsername;
  });
}

function toggle(user) {
  return act(async () => {
    const updated = await request(`/compute/platform-users/${user.id}`, {
      method: "PATCH", body: { allowed: !user.allowed },
    });
    page.value.users = page.value.users.map((row) => row.id === updated.id ? updated : row);
    feedback.value = `${updated.username} 的平台 GPU 权限已${updated.allowed ? "恢复" : "暂停"}。`;
  });
}

onMounted(() => load());
</script>

<template>
  <section class="panel">
    <div class="section-heading"><h2>平台 GPU 用户权限</h2></div>
    <p class="field-help">暂停权限后，该账号的排队任务会暂停领取，正在执行的任务可以完成。</p>
    <form class="form-grid" @submit.prevent="load(0, filter.trim())">
      <div>
        <label class="field-label" for="platform-user-search">按用户名搜索</label>
        <input id="platform-user-search" v-model="filter" type="search" maxlength="64" :disabled="busy" />
      </div>
      <div><button type="submit" class="button secondary" :disabled="busy">搜索</button></div>
    </form>
    <ErrorNotice :error="error" />
    <p v-if="feedback" class="notice success-notice" role="status">{{ feedback }}</p>
    <p v-else-if="busy && !page" class="field-help" role="status">正在读取普通账号…</p>
    <template v-if="page">
      <p v-if="!page.users.length" class="field-help">没有匹配的普通账号。</p>
      <article v-for="user in page.users" :key="user.id" class="compute-node">
        <h3>{{ user.display_name || user.username }}</h3>
        <p v-if="user.display_name" class="field-help">{{ user.username }}</p>
        <div class="detail-actions">
          <span>{{ user.allowed ? "可以使用平台 GPU" : "平台 GPU 权限已暂停" }}</span>
          <button type="button" class="button secondary" :disabled="busy"
                  :aria-label="`对 ${user.username} ${user.allowed ? '暂停' : '恢复'}平台 GPU 权限`"
                  @click="toggle(user)">{{ user.allowed ? "暂停使用" : "恢复使用" }}</button>
        </div>
      </article>
      <div v-if="offset || page.has_more" class="detail-actions">
        <button type="button" class="button secondary" :disabled="busy || offset === 0"
                @click="load(offset - pageSize)">上一页</button>
        <button type="button" class="button secondary" :disabled="busy || !page.has_more"
                @click="load(offset + pageSize)">下一页</button>
      </div>
    </template>
  </section>
</template>
