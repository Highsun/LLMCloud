# 任务管理更新部署交接（2026-12-17）

交付分支为 `codex/task-management-20261217`，基于 `8a592e8`。本轮需要同步更新中央 API、前端静态文件和已有 SQLite 任务表。AutoDL Agent 协议、模型和训练参数保持不变。本地回归使用隔离数据库和模拟执行，服务器部署与真实 GPU 验收待进行。

## 拉取与升级

1. 记录当前部署版本，保留旧前端构建和服务配置。按[远端算力交接](../autodl-remote-compute-handoff.md)停止接单，等在途训练、推理和归档完成，暂停写入，停止 Agent、中央 API 及使用同一数据库的 Worker。备份数据库及对应持久化文件。
2. 在干净的部署仓库中拉取交付分支，核对提交号。保留服务器自己的环境配置。如有本地修改或分支分叉，先核对差异。

   ```bash
   git fetch origin
   git switch codex/task-management-20261217
   git pull --ff-only origin codex/task-management-20261217
   git rev-parse --short HEAD
   uv sync --locked --no-dev
   (cd frontend && npm ci && npm run build)
   ```

3. 在仓库根目录以服务用户执行迁移。先将中央 API 实际使用的环境配置加载到当前会话，核对数据库和数据目录。systemd 模板使用 `/etc/llmcloud/cpu.env`，普通登录终端不会自动继承该配置。

   ```bash
   uv run --locked --no-dev python scripts/migrate_tasks.py --check
   ```

   - `current` 表示无需迁移。
   - 仅当报告为 `ready` 且任务数量符合预期时执行下列命令。记录 `backup_path`，复查结果应为 `current`，任务数量保持不变。
   - 已有业务库返回 `not_initialized` 时先核对实际数据库路径。其余异常参见[任务存储说明](../task-storage.md#显式迁移)，保留原库和备份。

   ```bash
   uv run --locked --no-dev python scripts/migrate_tasks.py --apply
   uv run --locked --no-dev python scripts/migrate_tasks.py --check
   ```

4. 启动中央 API，核对 `/api/v1/health` 以及 `/openapi.json` 中的任务改名接口和查询参数。按原站点配置发布 `frontend/dist`，恢复 Agent 和接单。若要退回旧版本，停写后配套恢复旧代码、静态文件与数据库及文件快照，保留升级后产生的新数据。

## 实机测试清单

- 旧任务保留编号、状态和归属。给已完成任务改名，刷新后确认概览、列表、详情和推理选择器一致。清空名称恢复默认编号，原 Adapter 仍可下载。
- 配置微调分别验证名称留空和自定义名称。确认提交结果的两个按钮样式一致，查看详情能定位到卡片。
- 按名称、短编号、创建时间与状态组合查询。每页 20 条，多页可直接跳转。观察至少两轮自动刷新，确认表格和详情位置稳定。
- 检查 GPU 节点操作按钮间距和禁用状态。使用计划中的小任务确认 AutoDL 领取、训练进度、Loss、日志、归档、下载与推理结果。
