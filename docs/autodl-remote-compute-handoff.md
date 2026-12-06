# AutoDL 远程算力上线交接

开发基线为评审提交 `8198fbd`，本地功能分支为 `feature/autodl-remote-compute`。队友使用双方确认的功能提交安装，记录该提交、`uv.lock` 摘要、实例规格、公网入口与逐项验收结果。开发任务的实测范围见[本地验证记录](worklogs/2026-12-06-autodl-remote-compute.md)。[评审方案](autodl-remote-compute-development.md)

## 阿里云 CPU 服务

1. 在 Linux 创建专用服务用户和持久盘。以下用 `/srv/llmcloud` 安装代码，`/srv/llmcloud-state` 保存 SQLite、数据集、产物和日志。确认服务用户能读取代码和写入持久目录，Nginx 只需要读取前端静态目录。对旧库先确认数据集、任务和账户迁移版本，保留原备份及所有者映射。旧库中无归属的数据需按现行账户升级流程显式处理。[账户迁移](authentication.md)
2. 安装评审确定的 Python 3.12、uv 和 Node，使用同一功能版本构建。

   ```bash
   uv sync --locked --no-dev
   (cd frontend && npm ci && npm run build)
   ```

3. 将以下配置写到服务用户可读的 `/etc/llmcloud/cpu.env`，把示例域名和 UUID 改为目标值。管理员应使用已有账户 UUID。新环境可先启动并注册团队账户，从登录后的 `/api/v1/auth/me` 取 UUID，填入环境文件后重启。普通注册账户不会自动获得平台权限。

   ```dotenv
   APP_ENV=production
   AUTH_ENABLED=true
   AUTH_COOKIE_SECURE=true
   COMPUTE_ENABLED=true
   CORS_ORIGINS=["https://llmcloud.example.org"]
   DATA_DIR=/srv/llmcloud-state/data
   LOG_DIR=/srv/llmcloud-state/logs
   COMPUTE_ADMIN_IDS=["替换为管理员UUID"]
   COMPUTE_PLATFORM_USER_IDS=[]
   COMPUTE_DEFAULT_TEMPLATE_SHA256=cd8e9439f0570856fd70470bf8889ebd8b5d1107207f67a5efb46e342330527f
   COMPUTE_DEFAULT_MIN_MEMORY_MIB=6000
   COMPUTE_DEFAULT_MAX_SEQ_LENGTH=512
   COMPUTE_DEFAULT_MAX_BATCH=1
   COMPUTE_DEFAULT_MAX_STEPS=100
   COMPUTE_QUEUE_LIMIT=24
   COMPUTE_ACCOUNT_QUEUE_LIMIT=3
   COMPUTE_ACCOUNT_RUNNING_LIMIT=1
   COMPUTE_QUEUE_SECONDS=86400
   COMPUTE_RUN_SECONDS=1800
   COMPUTE_MIN_FREE_BYTES=536870912
   COMPUTE_STAGING_BYTES=8589934592
   COMPUTE_STAGING_RETENTION_SECONDS=86400
   COMPUTE_SECOND_ENABLED=false
   ```

   以上为部署初值。中央按活跃训练数预留每槽最多 320 MiB 的回传空间。管理员根据目标 GPU 实测结果设置显存、序列长度、步数、运行时长和队列额度。演示可临时设置 `TRAINING_MAX_STEPS=2` 并用至少两个优化步的样例配置。远端运行步数按数据行数、梯度累积和训练轮数计算，再受模型及环境上限约束。实际提交的步数上限、精度和模型版本保存在任务快照中。

4. 新库随服务创建。已有本机 GPU 或账户库先停 API、Worker 和 Agent，把环境文件加载到迁移命令的 shell，用服务用户执行 `--check`。确认是 `ready` 后应用，记录备份文件位置。遇到 `unsupported` 时先核对旧表版本与历史文件归属。

   ```bash
   uv run --locked --no-dev python scripts/migrate_compute.py --check
   uv run --locked --no-dev python scripts/migrate_compute.py --apply --services-stopped
   uv run --locked --no-dev python scripts/migrate_compute.py --check
   ```

5. 使用 [CPU 服务模板](../deploy/autodl-cpu.service.example) 配置 systemd 或用 `bash scripts/start_compute_api.sh` 启动。API 只监听回环地址，远端训练和推理不需要启动本机 Worker 或 Redis。使用 [Nginx HTTPS 模板](../deploy/autodl-nginx.conf)，替换路径及证书后运行 `nginx -t`。安全组只公开 HTTPS 和受团队限制的管理入口。代理按路径分别限制 JSON、数据集、流块和产物大小，并保留 90 秒推理等待预算。避免把请求正文、Authorization、Cookie 或令牌写入代理日志。
6. 用实际 HTTPS 访问 `/api/v1/health` 和 `/openapi.json`。分别确认站点、节点心跳、模型就绪和接单开关。记录从在线请求到 Agent 领取推理的耗时，目标小于 10 秒。用实际公网链路检查 512 KiB 流块、最大预期 Adapter 文件传输和限额响应。

## AutoDL Agent 和模型缓存

1. 在 AutoDL 控制台新建按量测试实例，核对 `nvidia-smi`、用户权限、持久数据盘和访问 CPU 站点的出站 HTTPS。实例侧无需公开应用端口。安装同一版代码和 `uv sync --locked --no-dev --extra training`。将 GPU 锁目录、Agent 工作目录、模型缓存放在明确的挂载点，并用运行账户管理。与其他同机 GPU 进程协作时共用每块物理 GPU 的锁目录。
2. 管理员预先下载 0.5B 并离线校验。准备阶段是独立联网操作，Agent 执行阶段使用离线缓存。

   ```bash
   export HF_HUB_CACHE=/srv/llmcloud-gpu/hub
   export CUDA_VISIBLE_DEVICES=0
   uv run --locked --no-dev --extra training python scripts/prepare_model.py prepare \
     --model Qwen/Qwen2.5-0.5B-Instruct --revision 7ae557604adf67be50417f59c2c2f167def9a775 \
     --cache-dir "$HF_HUB_CACHE"
   uv run --locked --no-dev --extra training python scripts/prepare_model.py check \
     --model Qwen/Qwen2.5-0.5B-Instruct --revision 7ae557604adf67be50417f59c2c2f167def9a775 \
     --cache-dir "$HF_HUB_CACHE" --gpu
   ```

3. 在「GPU 算力」页面签发平台或个人绑定码。登录 GPU 主机，用运行账户执行绑定，按终端提示输入一次性码。绑定码有效 10 分钟。

   ```bash
   export LLMCLOUD_SERVER=https://llmcloud.example.org
   export LLMCLOUD_AGENT_DIR=/srv/llmcloud-gpu/agent
   export LLMCLOUD_GPU_LOCK_DIR=/srv/llmcloud-gpu/gpu0
   export HF_HUB_CACHE=/srv/llmcloud-gpu/hub
   bash scripts/start_compute_agent.sh enroll
   bash scripts/start_compute_agent.sh run
   ```

   Agent 目录需属于运行账户且权限为 `0700`，凭据为目录下的 `credentials.json`，权限为 `0600`。管理员在节点在线并显示正确的模型 revision 后开启平台接单。启用 systemd 的环境参考 [Agent 服务模板](../deploy/autodl-agent.service.example)。普通 AutoDL 容器可用现有的 `tmux` 会话或进程管理器执行同一入口，重启 Agent 时继续使用原状态目录。令牌轮换前停止接单并排空节点，停 Agent 后用页面一次性显示的新凭据更新私有凭据文件，再重启并检查心跳。镜像只保存环境和程序，绑定信息及工作目录留在镜像之外。[AutoDL 实例环境](https://api.autodl.com/docs/env/) · [保存镜像](https://www.autodl.com/docs/save_image/)

4. 1.5B 候选开放前，在目标实例解析并记录官方完整 revision，用相同 `prepare` 和 `check --gpu` 命令验证选定配置。使用固定 `--model Qwen/Qwen2.5-1.5B-Instruct` 和该 revision 完成独立 LoRA、中央下载审计和新进程重载。专用本地验收入口可在隔离库配置候选并测远端链路。记录模板摘要、精度、序列长度、显存、步数、耗时和产物摘要，评审通过后再在发布配置加入 `COMPUTE_SECOND_REVISION`、`COMPUTE_SECOND_TEMPLATE_SHA256` 和实测限制，并开启 `COMPUTE_SECOND_ENABLED`。管理员可按同法从校验结果设置 `COMPUTE_DEFAULT_TEMPLATE_SHA256`。下架候选时保留历史任务原 revision、Adapter 和相应缓存的恢复能力。

## 归档、备份、恢复和回滚

1. 在管理员页面对涉及节点停止接单。已领取任务继续执行与回传。等待所有节点没有活跃执行和待归档记录后，暂停站点业务写入，关闭 API。旧节点失联时确认 GPU 进程确实结束且无可恢复产物，再按执行 UUID 发起对账。对失联个人节点，所有者提供节点与执行 UUID，管理员通过 `POST /api/v1/compute/reconcile` 确认该执行停止，接口不返回个人任务内容。待归档执行由中央根据持久化意图重试发布。如正式路径与待发布内容冲突，保留两份文件并核对摘要。
2. 远端模式使用 SQLite WAL。使用 SQLite backup API 生成一致的库副本。在停写窗口备份同一时点的 SQLite、`DATA_DIR/datasets`、`DATA_DIR/outputs` 和 `LOG_DIR/tasks`。业务写入仍暂停时执行 SQLite backup 和文件快照。用独立存储和服务账户权限保护副本。以下命令假设 `DATABASE_URL` 使用默认数据库位置、备份目录为空。

   ```bash
   umask 077
   export BACKUP=/mnt/llmcloud-backups/REPLACE_WITH_SNAPSHOT_ID
   install -d -m 700 "$BACKUP"
   uv run --locked --no-dev python -c 'import os,sqlite3; from pathlib import Path; source=sqlite3.connect((Path(os.environ["DATA_DIR"])/"llmcloud.db").resolve().as_uri()+"?mode=ro",uri=True); target=sqlite3.connect(Path(os.environ["BACKUP"])/"llmcloud.db"); source.backup(target); assert target.execute("PRAGMA integrity_check").fetchone()==("ok",); target.close(); source.close()'
   tar -C "$DATA_DIR" -cpf "$BACKUP/data.tar" datasets outputs
   tar -C "$LOG_DIR" -cpf "$BACKUP/logs.tar" tasks
   (cd "$BACKUP" && sha256sum llmcloud.db data.tar logs.tar > SHA256SUMS)
   ```

   对使用独立 SQLite 路径的场景，备份命令中的源路径改为实际文件。备份前由部署同学记录保留周期、备份频率、容量阈值、RPO 和 RTO。备份后从完整任务中抽验归档清单、数据集引用和正式 ZIP。按此时点的节点凭据与账户授权一起做恢复判断。
3. 在隔离目录还原。先执行 `sha256sum -c SHA256SUMS`，把 SQLite 副本、数据和日志分别恢复到空目录及记录的目录结构，保留原库和文件快照。用相同代码启动隔离 CPU 服务，确认账户归属、任务历史、Loss、日志和 Adapter 下载。对抽样任务用 `scripts/check_training_artifacts.py` 复核。恢复旧时点时保持 Agent 停止、节点停止接单，核对恢复点之后的执行和节点令牌。必要时撤销历史节点并重新绑定，避免旧 Agent 连到恢复库。
4. 功能回滚先停止接单并处置在途任务。关闭 `COMPUTE_ENABLED` 的同版代码仍可读取旧任务和已归档下载，省略算力目标的新训练按本机模式处理。需返回旧代码时用对应版本的完整数据库及文件快照恢复，保留新库及已发布归档的独立副本。

## 云端验收顺序

| 步骤 | 队友执行和记录 |
| --- | --- |
| 平台链路 | 在浏览器上传小数据，默认选择 0.5B 和平台 GPU，记录 task ID、节点 ID、revision、两步 Loss、日志与归档清单摘要。训练或上传中断网，再恢复，确认同一 execution ID 续传。 |
| 磁盘和归档 | 在可丢弃的测试数据盘模拟空间不足及回传失败，确认可重试并保持 `RUNNING`。恢复容量后验证原执行只归档一次。 |
| 个人隔离 | 两个账户分别绑定并提交任务，核对跨账号无法读取数据、任务、节点和产物。训练期间尝试同节点推理，确认 `GPU_BUSY`。 |
| 停止接单 | 一个任务运行、另一个排队时停止新接单。确认原执行仍可回传，队列保留。等中央完成归档且显示「可以关机或释放」，下载并记录 ZIP 和 manifest 的 SHA-256。 |
| 释放和换机 | 经团队确认后在 AutoDL 控制台释放可丢弃的测试实例。用原账户查看同一历史并重新下载，核对字节摘要。用私有镜像新建另一实例，恢复并校验固定 revision 模型缓存，新签码绑定，用该节点对同一 Adapter 做基础/LoRA 对比推理，记录新节点编号和结果。 |
| 独立复载 | 在新实例把下载 ZIP 解包到隔离的 `DATA_DIR/outputs/`，以 `--task-id`、`--data-dir` 和 `--revision` 运行 `scripts/check_training_artifacts.py`。再用 `scripts/reload_adapter.py` 加同一组参数以及 `--cache-dir`、`--prompt`、`--compare`，在新进程验证生成。 |
| 备份试恢复 | 在隔离服务按同一时点的 SQLite 和文件快照恢复，用两个账户验证访问权限并抽检下载、日志和归档哈希。 |

验收记录保留通过、失败和未执行项，附实际提交、站点、GPU、环境摘要、任务与执行 UUID、模型 revision、下载及归档摘要、远端领取时延、释放后核对和备份恢复结果。实例开关机由操作者通过控制台完成。[AutoDL 数据保留规则](https://www.autodl.com/docs/instance_data/) · [AutoDL 计费](https://www.autodl.com/docs/price/)
