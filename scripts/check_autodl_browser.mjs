// Drive the built site against a disposable authenticated CPU API. No GPU substitute.
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(new URL("../frontend/package.json", import.meta.url));
const { chromium } = require("@playwright/test");
const base = process.env.LLMCLOUD_TEST_URL || "http://127.0.0.1:18000";
const browser = await chromium.launch({
  executablePath: process.env.LLMCLOUD_BROWSER || undefined,
  headless: true,
});
const password = "isolated-autodl-browser-fixture";
const nonce = Date.now().toString(36);

async function account(username) {
  const context = await browser.newContext({ baseURL: base });
  const page = await context.newPage();
  await page.goto("/");
  await page.getByRole("button", { name: "没有账户？注册" }).click();
  await page.getByLabel("用户名").fill(username);
  await page.locator("#auth-password").fill(password);
  await page.getByRole("button", { name: "注册并登录" }).click();
  await page.getByRole("link", { name: "GPU 算力" }).waitFor();
  return { context, page };
}

try {
  const admin = await account("autodl-admin-" + nonce);
  const elevated = await admin.context.request.post("/__test__/autodl-admin");
  assert.equal(elevated.status(), 200);
  await admin.page.reload();
  await admin.page.getByRole("link", { name: "GPU 算力" }).click();
  await admin.page.getByLabel("节点类型").selectOption("platform");
  await admin.page.getByLabel("节点名称").fill("浏览器平台节点");
  await admin.page.getByRole("button", { name: "生成一次性绑定码" }).click();
  const grant = admin.page.getByRole("status").locator("code.mono");
  await grant.waitFor();
  const enrolled = await admin.context.request.post("/api/v1/agents/enroll", { data: { code: await grant.textContent() } });
  assert.equal(enrolled.status(), 201);
  const platform = admin.page.locator("article").filter({ hasText: "浏览器平台节点" });
  await admin.page.getByRole("button", { name: "刷新节点" }).click();
  await platform.getByText("可以关机或释放。", { exact: false }).waitFor();
  await platform.getByRole("button", { name: "开放接单" }).click();
  await platform.getByRole("button", { name: "停止接单" }).waitFor();

  const person = await account("autodl-user-" + nonce);
  await person.page.getByRole("link", { name: "GPU 算力" }).click();
  assert.equal(await person.page.getByRole("heading", { name: "平台节点管理" }).count(), 0);
  await person.page.getByLabel("节点名称").fill("浏览器个人节点");
  await person.page.getByRole("button", { name: "生成一次性绑定码" }).click();
  const personalGrant = person.page.getByRole("status").locator("code.mono");
  await personalGrant.waitFor();
  const personal = await person.context.request.post("/api/v1/agents/enroll", {
    data: { code: await personalGrant.textContent() },
  });
  assert.equal(personal.status(), 201);
  const { node_id: nodeId } = await personal.json();
  const dataset = await person.context.request.post("/api/v1/datasets", {
    multipart: { file: { name: "tiny.jsonl", mimeType: "application/json",
      buffer: Buffer.from('{"instruction":"test","output":"ok"}\n') } },
  });
  assert.equal(dataset.status(), 201);
  const { id: datasetId } = await dataset.json();
  await person.page.getByRole("button", { name: "刷新节点" }).click();
  await person.page.getByRole("heading", { name: "浏览器个人节点" }).waitFor();
  await person.page.getByRole("button", { name: "刷新服务状态" }).click();
  await person.page.getByRole("link", { name: "配置微调" }).click();
  await person.page.getByLabel("训练数据集").selectOption(datasetId);
  await person.page.getByLabel("算力来源").selectOption(nodeId);
  await person.page.getByText("训练数据将发送到所选个人 GPU。").waitFor();
  assert.equal(await person.page.getByLabel("基础模型").inputValue(), "Qwen/Qwen2.5-0.5B-Instruct");
  const [response] = await Promise.all([
    person.page.waitForResponse((result) => result.url().endsWith("/api/v1/tasks") && result.request().method() === "POST"),
    person.page.getByRole("button", { name: "提交训练任务" }).click(),
  ]);
  assert.equal(response.status(), 202);
  assert.deepEqual((await response.json()).execution.target, { kind: "personal", node_id: nodeId });
  await person.page.getByRole("link", { name: "查看原任务" }).click();
  await person.page.getByText("我的 GPU · 等待 GPU 上线或开放接单", { exact: false }).waitFor();
  await person.page.getByRole("button", { name: "取消排队" }).click();
  await person.page.getByText("已取消", { exact: true }).waitFor();
  console.log(JSON.stringify({ admin_controls: true, personal_isolation: true,
    default_model: true, compute_selector: true, cancel_queued: true }));
} finally {
  await browser.close();
}
