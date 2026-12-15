# AutoDL 远程算力上线交接

接续分支为 `feature/autodl-remote-compute`。部署时记录实际检出的提交、`uv.lock` 摘要、实例规格、HTTPS 入口和逐项验收结果。[评审方案](autodl-remote-compute-development.md) · [本地验证记录](worklogs/2026-12-06-autodl-remote-compute.md)

## 备案完成后的队友接续

2026-12-15 已从公网确认 [https://llmcloud.xyz](https://llmcloud.xyz/) 可访问。首次模拟续期遇到备案拦截，后续公网复查未再看到拦截页。请按[验证记录](worklogs/2026-12-15-https-rollout.md)在服务器复测续期，保留现有站点配置和数据。

1. 在浏览器和 AutoDL 主机分别确认 `https://llmcloud.xyz/api/v1/health` 与 `https://llmcloud.xyz/openapi.json` 可访问。Agent 使用主站地址 `https://llmcloud.xyz`。在真实上传流程检查代理大小限制。
2. 在 AutoDL 创建带持久盘的 GPU 实例，检出与 CPU 服务相同的功能版本，安装锁定训练依赖。按[下文命令](#autodl-agent-和模型缓存)准备并校验固定 revision 的 Qwen2.5-0.5B-Instruct。先通过 CUDA 探测和模型缓存检查，再在网页开放接单。
3. 用算力管理员登录网站，打开「GPU 算力」，填可识别的节点名称，如 `AutoDL-测试卡-01`，类型选「平台节点」。在 GPU 主机的 LLMCloud 目录粘贴「复制接入命令」得到的命令。看到绑定提示后，在页面生成并复制一次性**节点绑定码**，回终端粘贴。绑定成功后 Agent 会立即启动。下次使用同一状态目录和同一站点地址，运行原命令即可恢复连接。
4. 在「平台节点管理」刷新，确认节点在线、GPU 型号和显存符合预期，模型列表包含正确的 Qwen revision，再点「开放接单」。已登录的普通账号默认有权使用平台 GPU。管理员可在「平台 GPU 用户权限」搜索账号并暂停或恢复权限。
5. 用独立的普通账号上传小型 JSONL，在「配置微调」选择 Qwen2.5-0.5B-Instruct 和「平台 GPU」，提交短任务。两步冒烟可用 16 行格式样例，训练轮数 1、批次 1、梯度累积 8、最大序列长度 128、日志步数 1。记录任务和执行 UUID，核对平台节点实际领取、两点 Loss、训练日志、中央归档和浏览器 Adapter 下载。
6. 结束时先停止节点接单，等任务回传归档且页面显示「可以关机或释放」，再停 Agent 和测试实例。保留中央数据库、产物、日志和配置。后续按[云端验收顺序](#云端验收顺序)补 HTTPS 断线续传、释放后下载、换机重载和备份恢复证据。

### 2026-12-08 快捷接入与训练时钟验证

- 正式 HTTPS 的「GPU 算力」页面分别提供「复制接入命令」和「复制绑定码」。接入命令只包含站点地址，首次成功绑定后直接启动 Agent。回环 SSH 预览提供「复制绑定码」。Windows 本机测试可用本机启动器恢复预览和既有节点。
- 上一轮 WSL 任务在 12 步训练完成后遇到指标时间倒退，未通过独立产物校验。GPU 执行端现在从训练开始时的 UTC 锚点和单调计时产生日志、指标与清单时间，仍由原审计器检查产物。更新 GPU 主机代码并重启 Agent 后生效。以原 96 行测试数据和同一训练配置在 RTX 3060 本地复测，12/12 步用时 26.39 秒，12 个文件、96 个 LoRA 张量通过独立审计。
- 浏览器已验证 HTTPS 接入命令、单独复制绑定码和回环预览行为。Linux 接入入口已覆盖首次注册、失败停止、凭据复用及旧命令兼容。正式域名及 AutoDL 上机验证按上面的顺序执行。
- 已在阿里云 SSH 私有预览部署 `f40c799`，沿用现有 SQLite 和站点配置。部署后核对了新版首页及构建资产的摘要、API 健康检查、算力及用户权限接口，以及已绑定的 RTX 3060 节点认证。正式 HTTPS 上线后可在同一页面验证接入命令按钮。

### 2026-12-07 已验证范围

阿里云 CPU 站点通过受限 SSH 预览完成了一次普通账户训练。管理员提供的平台节点为本地 WSL RTX 3060 Laptop GPU。任务 `6cbee065-fd06-4f8f-b11e-e80f5c508cb1` 使用 Qwen2.5-0.5B-Instruct、BF16，完成 2/2 步，用时 19.07 秒，训练 Loss 为 6.7354 和 3.1757。本地独立审计通过 12 个产物文件、96 个 LoRA 张量，云端执行查询返回 `finished`。本次记录确认中央归档，普通账号浏览器下载由使用者在页面验证。

权限更新部署前已备份原 SQLite，管理员暂停和恢复权限通过浏览器验证。AutoDL 实例、公网 HTTPS、实例释放后下载和换机重载留到备案完成后验收。

## 阿里云 CPU 服务

1. 在 Linux 创建专用服务用户和持久盘。以下用 `/srv/llmcloud` 安装代码，`/srv/llmcloud-state` 保存 SQLite、数据集、产物和日志。确认服务用户能读取代码和写入持久目录，Nginx 只需要读取前端静态目录。对旧库先确认数据集、任务和账户迁移版本，保留原备份及所有者映射。旧库中无归属的数据需按现行账户升级流程显式处理。[账户迁移](authentication.md)
2. 安装评审确定的 Python 3.12、uv 和 Node，使用同一功能版本构建。

   ```bash
   uv sync --locked --no-dev
   (cd frontend && npm ci && npm run build)
   ```

3. 将以下配置写到服务用户可读的 `/etc/llmcloud/cpu.env`，把示例域名和 UUID 改为目标值。新环境可用已有账号授权管理员，从登录后的 `/api/v1/auth/me` 取 UUID，填入管理员名单后重启。也可按下文签发管理员注册码。普通账号登录后按平台默认权限和账号例外使用平台 GPU。

   ```dotenv
   APP_ENV=production
   AUTH_ENABLED=true
   AUTH_COOKIE_SECURE=true
   COMPUTE_ENABLED=true
   CORS_ORIGINS=["https://llmcloud.example.org"]
   DATA_DIR=/srv/llmcloud-state/data
   LOG_DIR=/srv/llmcloud-state/logs
   COMPUTE_ADMIN_IDS=["替换为管理员UUID"]
   COMPUTE_PLATFORM_DEFAULT_ALLOWED=true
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

### 管理员注册

现有账户继续可通过 `COMPUTE_ADMIN_IDS` 授权。要让新账户在注册时获得算力管理员权限，在服务器终端运行 `sudo python3 scripts/configure_admin_invite.py`，输入六位数字并重启 CPU API。命令以隐藏输入读取注册码，写入默认的 `/etc/llmcloud/cpu.env`，并生成供数据库追踪该次签发的随机标识。已有远程算力数据库使用上面的 `migrate_compute.py` 先检查、备份并显式升级。

注册页在有可用注册码时显示「算力管理员」选项。验证和账户创建在同一个 SQLite 事务内完成，成功后该次签发只能使用一次。连续输入五个错误码后，需要签发新的注册码。普通注册照常开放。已成功注册的算力管理员保存在原数据库中，可在续签或移除注册码后继续管理平台节点。已注册的普通账户用 `COMPUTE_ADMIN_IDS` 授权即可。

### 平台 GPU 用户权限

管理员在「GPU 算力 → 平台 GPU 用户权限」搜索普通账号，点击「暂停使用」或「恢复使用」。账号例外保存在 SQLite 中，重启后继续生效。节点的「开放接单」决定它是否领取任务。账号权限暂停后，已排队的训练等待恢复权限，已领取的执行可正常完成。

新部署默认向所有已登录账号开放。如果旧环境配置了非空 `COMPUTE_PLATFORM_USER_IDS`，会沿用原白名单，直至显式设置 `COMPUTE_PLATFORM_DEFAULT_ALLOWED=true`。设置为 `false` 时，只有旧名单、已单独放行的普通账号及管理员可用。网页保存的单账号权限优先于部署默认值与旧名单。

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

3. 在 GPU 主机用运行账户执行接入命令。已有节点继续使用原来的 `LLMCLOUD_AGENT_DIR`。新节点可省略这个变量，程序会按 HTTPS 站点在 `${XDG_DATA_HOME:-$HOME/.local/share}/llmcloud/agents/` 下建立独立状态目录。AutoDL 上指定持久盘位置便于实例重启后恢复。

   ```bash
   export LLMCLOUD_AGENT_DIR=/srv/llmcloud-gpu/agent
   export LLMCLOUD_GPU_LOCK_DIR=/srv/llmcloud-gpu/gpu0
   export HF_HUB_CACHE=/srv/llmcloud-gpu/hub
   bash scripts/start_compute_agent.sh connect https://llmcloud.example.org
   ```

   首次连接时回到「GPU 算力」页面生成并复制绑定码，在终端隐藏输入提示中粘贴。绑定码有效 10 分钟。使用相同目录再次运行接入命令会复用凭据。需要单独绑定或由 systemd 启动时，可继续使用原有的 `enroll` 与 `run`。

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
