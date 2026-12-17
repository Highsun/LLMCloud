import { randomUUID } from "node:crypto";
import { expect, test } from "@playwright/test";

// Real TCP API, upload validation, SQLite, runtime OpenAPI and idempotency.
// Publisher and repository progress controls are explicitly synthetic: no Redis/GPU.
const raw = Buffer.from('{"instruction":"云计算是什么？","output":"按需提供计算资源。"}\n');
const submitButton = (page) => page.getByRole("button", { name: "提交训练任务", exact: true });
const detail = (page) => page.locator(".task-detail");
const isPost = (response) => response.url().endsWith("/api/v1/tasks") && response.request().method() === "POST";
const taskReads = (page, id) => page.waitForResponse((r) => r.url().endsWith(`/api/v1/tasks/${id}`) && r.request().method() === "GET");
let dataset;

test.beforeEach(async ({ page, request }) => {
  await request.post("http://127.0.0.1:18000/__test__/publisher", { data: { mode: "accepted" } });
  const response = await request.post("/api/v1/datasets", { multipart: {
    file: { name: "m3-browser.jsonl", mimeType: "application/x-ndjson", buffer: raw }, name: `M3-${randomUUID()}`,
  } });
  expect(response.status()).toBe(201);
  dataset = await response.json();
  await page.goto("/#training");
  await expect(page.locator("#training-dataset")).toBeEnabled();
  await page.locator("#training-dataset").selectOption(dataset.id);
  await expect(submitButton(page)).toBeEnabled();
});

async function submit(page) {
  const pending = page.waitForResponse(isPost);
  await submitButton(page).click();
  return pending;
}
async function openOriginal(page, id) {
  const pending = taskReads(page, id);
  await page.getByRole("link", { name: "查看原任务", exact: true }).click();
  await pending;
  await expect(detail(page)).toContainText(id);
}

test("真实 202/去重头/详情 config，刷新后查询原任务且不 POST", async ({ page, request }, info) => {
  let posts = 0;
  page.on("request", (r) => { if (r.method() === "POST" && r.url().endsWith("/api/v1/tasks")) posts++; });
  const response = await submit(page);
  expect(response.status()).toBe(202);
  const task = await response.json();
  const key = response.request().headers()["idempotency-key"];
  expect(key).toMatch(/^[0-9a-f-]{36}$/);
  await openOriginal(page, task.id);
  await expect(detail(page)).toContainText("排队中");
  await expect(detail(page)).toContainText("进度待确认");
  await expect(detail(page).locator(".config-snapshot")).toContainText('"lora_r": 8');
  // M4 publishes these real GET capabilities; QUEUED still cannot download.
  await expect(detail(page).getByRole("tab", { name: "Loss 曲线" })).toBeEnabled();
  await expect(detail(page).getByRole("tab", { name: "运行日志" })).toBeEnabled();
  await expect(detail(page).getByRole("button", { name: "下载 Adapter" })).toBeDisabled();
  await page.reload();
  await expect(detail(page)).toContainText(task.id);
  expect(posts).toBe(1);
  // Actual replay through production HTTP/SQL returns 200 and does not invoke Publisher twice.
  const before = await (await request.get("http://127.0.0.1:18000/__test__/publisher")).json();
  const replay = await request.post("/api/v1/tasks", { data: response.request().postDataJSON(), headers: { "Idempotency-Key": key } });
  expect(replay.status()).toBe(200);
  expect((await replay.json()).id).toBe(task.id);
  expect((await (await request.get("http://127.0.0.1:18000/__test__/publisher")).json()).calls.length).toBe(before.calls.length);
  await page.screenshot({ path: info.outputPath("m3-real-http-detail.png"), fullPage: true });
});

for (const [mode, code, label] of [["unknown", "DISPATCH_UNCERTAIN", "待派发"], ["not_sent", "DISPATCH_FAILED", "失败"]]) {
  test(`真实 503 ${code} 读取专用 task_id，查询同一条持久化记录`, async ({ page, request }) => {
    await request.post("http://127.0.0.1:18000/__test__/publisher", { data: { mode } });
    const response = await submit(page);
    expect(response.status()).toBe(503);
    const { error } = await response.json();
    expect(error.code).toBe(code);
    await expect(page.getByRole("alert")).toContainText(error.request_id);
    await expect(submitButton(page)).toBeDisabled();
    await openOriginal(page, error.task_id);
    await expect(detail(page)).toContainText(label);
    await expect(detail(page)).toContainText(code);
    expect((await (await request.get(`/api/v1/tasks/${error.task_id}`)).json()).id).toBe(error.task_id);
  });
}

test("服务端已提交但浏览器确认丢失：刷新不重发，手动同键确认得到 200 原任务", async ({ page, request }) => {
  await page.locator('#lora_r').fill('16');
  let first = true, originalId;
  const keys = [], bodies = [];
  await page.route("**/api/v1/tasks", async (route) => {
    if (route.request().method() !== "POST") return route.continue();
    keys.push(route.request().headers()["idempotency-key"]);
    bodies.push(route.request().postDataJSON());
    if (first) {
      first = false;
      const saved = await route.fetch(); // Commit through the real API before dropping its response.
      originalId = (await saved.json()).id;
      return route.abort("connectionfailed");
    }
    return route.continue();
  });
  await submitButton(page).click();
  await expect(page.getByRole("button", { name: "确认原提交", exact: true })).toBeEnabled();
  await expect(page.locator("#lora_r")).toBeDisabled();
  expect(keys.length).toBe(1);
  await page.reload();
  await expect(page.getByRole("button", { name: "确认原提交", exact: true })).toBeVisible();
  await expect(page.locator('#lora_r')).toHaveValue('16');
  expect(keys.length).toBe(1);
  const before = (await (await request.get("http://127.0.0.1:18000/__test__/publisher")).json()).calls.length;
  const pending = page.waitForResponse(isPost);
  await page.getByRole("button", { name: "确认原提交", exact: true }).click();
  expect((await pending).status()).toBe(200);
  expect(keys[0]).toBe(keys[1]);
  expect(bodies[0]).toEqual(bodies[1]);
  await openOriginal(page, originalId);
  await expect(detail(page).locator('.config-snapshot')).toContainText('"lora_r": 16');
  expect((await (await request.get("http://127.0.0.1:18000/__test__/publisher")).json()).calls.length).toBe(before);
});

test("真实详情加载/100% RUNNING/失败保留步数；终态停止详情轮询", async ({ page, request }) => {
  const task = await (await submit(page)).json();
  expect((await request.post(`http://127.0.0.1:18000/__test__/tasks/${task.id}`, { data: { mode: "loading" } })).ok()).toBe(true);
  await openOriginal(page, task.id);
  await expect(detail(page)).toContainText("训练中");
  await expect(detail(page)).toContainText("进度待确认");
  expect((await request.post(`http://127.0.0.1:18000/__test__/tasks/${task.id}`, { data: { mode: "progress" } })).ok()).toBe(true);
  await detail(page).getByRole("button", { name: "刷新任务详情" }).click();
  await expect(detail(page)).toContainText("100% · 等待产物校验与状态提交");
  await expect(detail(page)).toContainText("训练中");
  expect((await request.post(`http://127.0.0.1:18000/__test__/tasks/${task.id}`, { data: { mode: "failed" } })).ok()).toBe(true);
  await detail(page).getByRole("button", { name: "刷新任务详情" }).click();
  await expect(detail(page)).toContainText("TRAINING_FAILED");
  await expect(detail(page)).toContainText("2 / 2");
  let reads = 0;
  page.on("request", (r) => { if (r.url().endsWith(`/api/v1/tasks/${task.id}`)) reads++; });
  await page.waitForTimeout(2400);
  expect(reads).toBe(0);
});

test("两秒自动刷新时表格、详情和日志保持原位，响应后状态仍会更新", async ({ page, request }) => {
  const task = await (await submit(page)).json();
  await openOriginal(page, task.id);
  await detail(page).getByRole("tab", { name: "运行日志" }).click();
  await expect(detail(page).locator(".terminal")).toContainText("尚未产生日志");
  const positions = () => page.evaluate(() => {
    const top = (selector) => document.querySelector(selector).getBoundingClientRect().top + window.scrollY;
    return { header: top(".task-list thead"), row: top(".task-list tbody tr"),
      stats: top(".detail-stats"), logs: top(".terminal") };
  });
  const before = await positions();
  // Hold real polling requests so the assertion sees the in-flight layout, even on localhost.
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const pending = new Set();
  await page.route("**/api/v1/tasks**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (!path.endsWith("/metrics")) {
      pending.add(path);
      await gate;
    }
    await route.continue();
  });
  try {
    await expect.poll(() => pending.size).toBe(3);
    expect(await positions()).toEqual(before);
    await expect(detail(page).locator(".terminal")).toContainText("尚未产生日志");
    // The CPU fixture has no log file. Loading is a valid running state before the first step.
    const update = await request.post(`http://127.0.0.1:18000/__test__/tasks/${task.id}`, { data: { mode: "loading" } });
    expect(update.ok()).toBe(true);
  } finally {
    release();
  }
  await expect(detail(page)).toContainText("训练中");
  await expect(page.locator(".task-list tbody tr").first()).toContainText("训练中");
  await expect(detail(page).getByRole("button", { name: "刷新指标与日志" })).toBeEnabled();
  await expect(detail(page).getByRole("alert")).toHaveCount(0);
  expect(await positions()).toEqual(before);
});

test("真实 404 详情明确错误，并允许关闭面板", async ({ page }) => {
  const task = await (await submit(page)).json();
  await openOriginal(page, task.id);
  await page.route(`**/api/v1/tasks/${task.id}`, async (route) => {
    const missing = await route.fetch({ url: route.request().url().replace(task.id, randomUUID()) });
    expect(missing.status()).toBe(404);
    await route.fulfill({ response: missing });
  });
  await detail(page).getByRole("button", { name: "刷新任务详情" }).click();
  await expect(detail(page).getByRole("alert")).toContainText("不存在");
  await detail(page).getByRole("button", { name: "关闭任务详情" }).click();
  await expect(detail(page)).toHaveCount(0);
});

test("自定义名称可从列表和详情修改，保留原编号，清空恢复默认", async ({ page }, info) => {
  await page.locator("#task-name").fill("  课程问答实验  ");
  const task = await (await submit(page)).json();
  expect(task.name).toBe("课程问答实验");
  await openOriginal(page, task.id);
  const shortId = task.id.slice(0, 8);
  const row = page.getByRole("row").filter({ hasText: shortId });
  await expect(row.locator("strong")).toHaveText(task.name);
  await expect(detail(page)).toContainText(task.name);
  await row.getByRole("button", { name: "重命名" }).click();
  const dialog = page.getByRole("dialog", { name: "重命名任务" });
  const input = dialog.getByRole("textbox");
  await expect(input).toHaveValue(task.name);
  await input.fill("修改后取消");
  await input.press("Escape");
  await expect(row.locator("strong")).toHaveText(task.name);
  await row.getByRole("button", { name: "重命名" }).click();
  await input.fill("课程问答实验 · 复测");
  await dialog.screenshot({ path: info.outputPath("rename.png") });
  await input.press("Enter");
  await expect(row.locator("strong")).toHaveText("课程问答实验 · 复测");
  await expect(detail(page)).toContainText("课程问答实验 · 复测");
  await page.reload();
  await expect(row.locator("strong")).toHaveText("课程问答实验 · 复测");
  await expect(detail(page)).toContainText(task.id);
  await page.setViewportSize({ width: 390, height: 844 });
  await detail(page).getByRole("button", { name: "重命名" }).click();
  await expect(input).toHaveValue("课程问答实验 · 复测");
  await input.fill("");
  await dialog.getByRole("button", { name: "保存" }).click();
  await expect(row.locator("strong")).toHaveText(shortId);
  await expect(detail(page)).not.toContainText("复测");
  await page.goto("/#training");
  await page.getByRole("button", { name: "准备新的训练任务" }).click();
  await expect(page.locator("#task-name")).toHaveValue("");
  await expect(page.locator("#task-name")).toBeEnabled();
});

test("明确准备新任务后使用新去重键，同配置也创建独立任务", async ({ page }) => {
  const first = await submit(page);
  const original = await first.json();
  await expect(submitButton(page)).toBeDisabled();
  const originalLink = page.getByRole("link", { name: "查看原任务", exact: true });
  const newTask = page.getByRole("button", { name: "准备新的训练任务", exact: true });
  for (const action of [originalLink, newTask]) {
    await expect(action).toContainClass("button secondary");
  }
  for (const width of [1440, 1024, 390]) {
    await page.setViewportSize({ width, height: 844 });
    const notice = page.locator(".summary-panel .notice").filter({ has: newTask });
    expect(await notice.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    await notice.screenshot({ path: test.info().outputPath(`submission-${width}.png`) });
  }
  await newTask.click();
  const second = await submit(page);
  expect(second.request().headers()['idempotency-key']).not.toBe(first.request().headers()['idempotency-key']);
  expect((await second.json()).id).not.toBe(original.id);
});

for (const [width, height, reducedMotion] of [[1280, 720, "no-preference"], [390, 844, "reduce"]]) {
  test(`查看详情定位到顶栏下方，重复点击与切换任务均有效（${width}px）`, async ({ page, request }) => {
    await page.setViewportSize({ width, height });
    await page.emulateMedia({ reducedMotion });
    for (let i = 0; i < 10; i++) {
      const response = await request.post("/api/v1/tasks", { data: { dataset_id: dataset.id } });
      expect(response.status()).toBe(202);
    }
    await page.goto("/#tasks");
    const rows = page.getByRole("row").filter({ hasText: "查看详情" });
    await expect(rows.nth(9)).toBeAttached();
    await expect(detail(page)).toHaveCount(0);
    for (const index of [0, 0, 1]) {
      await page.evaluate(() => window.scrollTo(0, 0));
      const row = rows.nth(index);
      const prefix = await row.locator(".mono").innerText();
      await row.getByRole("button", { name: "查看详情" }).click();
      await expect(detail(page)).toBeFocused();
      await expect(detail(page).locator(".mono").first()).toContainText(prefix);
      await expect(detail(page).locator(".config-snapshot")).toContainText("lora_r");
      await expect.poll(() => detail(page).evaluate((card) => {
        const gap = card.getBoundingClientRect().top - document.querySelector(".topbar").getBoundingClientRect().bottom;
        return gap >= 0 && gap <= 32;
      })).toBe(true);
    }
    const id = await detail(page).locator(".mono").first().innerText();
    await page.evaluate(() => window.scrollTo(0, 0));
    await (await taskReads(page, id)).finished();
    await expect(detail(page).getByRole("button", { name: "刷新任务详情" })).toBeEnabled();
    expect(await page.evaluate(() => window.scrollY)).toBe(0);
  });
}

test("详情快速切换及关闭后，延迟旧响应不能覆盖选择或重开面板", async ({ page, request }) => {
  const create = async () => (await request.post('/api/v1/tasks', { data: { dataset_id: dataset.id } })).json();
  const a = await create(), b = await create();
  await page.goto('/#tasks');
  const row = (id) => page.getByRole('row').filter({ hasText: id.slice(0, 8) });
  let release, started;
  const gate = new Promise((resolve) => { release = resolve; });
  const arrived = new Promise((resolve) => { started = resolve; });
  await page.route(`**/api/v1/tasks/${a.id}`, async (route) => {
    const response = await route.fetch(); started(); await gate;
    await route.fulfill({ response }).catch(() => {});
  });
  await row(a.id).getByRole('button', { name: '查看详情' }).click();
  await arrived;
  await row(b.id).getByRole('button', { name: '查看详情' }).click();
  await expect(detail(page).locator('.config-snapshot')).toContainText('lora_r');
  release();
  await expect(detail(page).locator('.mono').first()).toHaveText(b.id);
  let finish, waiting;
  const delayed = new Promise((resolve) => { finish = resolve; });
  const pending = new Promise((resolve) => { waiting = resolve; });
  await page.route(`**/api/v1/tasks/${b.id}`, async (route) => {
    const response = await route.fetch(); waiting(); await delayed;
    await route.fulfill({ response }).catch(() => {});
  });
  await detail(page).getByRole('button', { name: '刷新任务详情' }).click();
  await pending;
  await detail(page).getByRole('button', { name: '关闭任务详情' }).click();
  finish();
  await expect(detail(page)).toHaveCount(0);
});

test("名称和编号跨页搜索，叠加创建时间与状态筛选，窄屏可清空", async ({ page, request }, info) => {
  const name = "课程搜索-" + randomUUID().slice(0, 8);
  const create = (name) => request.post("/api/v1/tasks", { data: { dataset_id: dataset.id, name } });
  const original = await (await create(name + " 首次")).json();
  for (let i = 0; i < 20; i++) expect((await create(name + " 后续")).status()).toBe(202);
  await page.goto("/#tasks");
  const toolbar = page.locator(".task-toolbar");
  const input = toolbar.getByRole("searchbox");
  const rows = page.locator("tbody tr");
  await expect(rows).toHaveCount(20);
  await expect(rows.filter({ hasText: original.name })).toHaveCount(0);
  for (const width of [1440, 1080, 390]) {
    await page.setViewportSize({ width, height: 850 });
    expect(await toolbar.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    await toolbar.screenshot({ path: info.outputPath(`search-${width}.png`) });
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await input.fill(name);
  await expect(page.locator(".pagination")).toContainText("共 21 条");
  await page.getByRole("button", { name: "下一页任务" }).click();
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText(original.name);
  await input.fill(original.id.slice(0, 8).toUpperCase());
  await input.press("Enter");
  await expect(page.locator(".pagination")).toContainText("1 / 1");
  await expect(rows.first()).toContainText(original.name);
  await input.fill(original.name);
  await expect(page.locator(".pagination")).toContainText("共 1 条");
  await toolbar.getByRole("button", { name: "排队中", exact: true }).click();
  await toolbar.getByRole("button", { name: "创建时间" }).click();
  const modal = page.getByRole("dialog", { name: "按创建时间筛选" });
  await modal.getByRole("button", { name: "今天" }).click();
  await expect(modal.getByLabel("开始时间")).toHaveValue(/T00:00$/);
  await expect(modal.getByLabel("结束时间")).toHaveValue(/T23:59$/);
  await modal.screenshot({ path: info.outputPath("time-filter.png") });
  const minute = await page.evaluate((timestamp) => {
    const d = new Date(timestamp);
    return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  }, original.created_at);
  await modal.getByLabel("开始时间").fill(minute);
  await modal.getByLabel("结束时间").fill("2000-01-01T00:00");
  await expect(modal.getByRole("alert")).toBeVisible();
  await modal.getByLabel("结束时间").fill(minute);
  const query = page.waitForResponse((r) => r.url().includes("created_before="));
  await modal.getByRole("button", { name: "应用筛选" }).click();
  const params = new URL((await query).url()).searchParams;
  expect(params.get("q")).toBe(original.name);
  expect(params.get("status")).toBe("QUEUED");
  expect(Date.parse(params.get("created_from"))).toBe(Math.floor(Date.parse(original.created_at) / 60000) * 60000);
  expect(Date.parse(params.get("created_before")) - Date.parse(params.get("created_from"))).toBe(60000);
  await expect(rows.first()).toContainText(original.name);
  await toolbar.screenshot({ path: info.outputPath("search-active.png") });
  await page.setViewportSize({ width: 390, height: 850 });
  await toolbar.screenshot({ path: info.outputPath("filtered-mobile.png") });
  await toolbar.getByRole("button", { name: "创建时间", exact: true }).click();
  await expect(modal.getByLabel("结束时间")).toHaveValue(minute);
  await modal.getByRole("button", { name: "重置" }).click();
  await expect(modal.getByLabel("开始时间")).toHaveValue("");
  await modal.getByRole("button", { name: "取消" }).click();
  await toolbar.getByRole("button", { name: "清除创建时间筛选" }).click();
  await expect(input).toHaveValue(original.name);
  await input.fill("不存在的任务-" + name);
  await page.getByRole("button", { name: "清空搜索条件" }).click();
  await expect(input).toHaveValue("");
  await expect(rows).toHaveCount(20);
});

test("任务页码跳转保留筛选，拒绝无效页码，切状态回首页", async ({ page, request }) => {
  for (let i = 0; i < 41; i++) expect((await request.post("/api/v1/tasks", { data: { dataset_id: dataset.id } })).status()).toBe(202);
  await page.goto("/#tasks");
  await page.getByRole("button", { name: "排队中", exact: true }).click();
  await expect(page.getByRole("button", { name: "下一页任务" })).toBeEnabled();
  const next = page.waitForResponse((r) => r.url().includes("page=2") && r.url().includes("status=QUEUED"));
  await page.getByRole("button", { name: "下一页任务" }).click();
  const second = await (await next).json();
  expect(second.page_size).toBe(20);
  await expect(page.locator("tbody tr")).toHaveCount(20);
  await expect(page.locator(".pagination")).toContainText("2 /");
  const input = page.getByRole("spinbutton", { name: "任务页码" });
  const jump = page.getByRole("button", { name: "跳转", exact: true });
  for (const invalid of ["0", "1.5", "9999"]) {
    await input.fill(invalid);
    await jump.click();
    expect(await input.evaluate((el) => el.validity.valid)).toBe(false);
    await expect(page.locator(".pagination")).toContainText("2 /");
  }
  const pageRead = (number) => page.waitForResponse((response) => {
    const url = new URL(response.url());
    return url.pathname.endsWith("/tasks") && url.searchParams.get("status") === "QUEUED"
      && url.searchParams.get("page") === String(number);
  });
  const lastPage = Number(await input.getAttribute("max"));
  const last = pageRead(lastPage);
  await input.fill(String(lastPage));
  await jump.click();
  const result = await (await last).json();
  await expect(page.locator("tbody tr")).toHaveCount(result.items.length);
  await expect(page.getByRole("button", { name: "下一页任务" })).toBeDisabled();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.locator(".pagination").evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  const back = pageRead(2);
  await input.fill("2");
  await input.press("Enter");
  await back;
  await expect(page.locator(".pagination")).toContainText("2 /");
  await input.fill("1");
  const filtered = page.waitForResponse((r) => r.url().includes("page=1") && r.url().includes("status=COMPLETED"));
  await page.getByRole("button", { name: "已完成", exact: true }).click(); await filtered;
  await expect(page.getByText("当前状态下没有任务", { exact: true })).toBeVisible();
  await expect(page.locator(".pagination")).toContainText("0 / 0");
  await expect(input).toHaveCount(0);
});

test("窄屏提交记录和任务详情可用，无页面横向溢出", async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const task = await (await submit(page)).json();
  await openOriginal(page, task.id);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath("m3-mobile-detail.png"), fullPage: true });
});
