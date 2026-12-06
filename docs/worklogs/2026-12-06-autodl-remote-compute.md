# AutoDL 本地开发验证

日期为 2026-12-06。功能分支从评审提交 `8198fbd` 建立。远端评审分支和 main 已核对，原工作区两个未提交文档文件保留。GPU 记录中的代码来源为 `8198fbd` 和当时的功能工作树改动，清单如实标为 dirty。开发阶段使用隔离 SQLite、Agent 状态与缓存，运行产物留在 E 盘 WSL。

| 阶段 | 本地证据 | 上线待验 |
| --- | --- | --- |
| 平台 GPU | 回环 TCP 上使用真实独立 Agent 和 RTX 3060。训练、实时指标、日志、中央归档和下载连通。丢失指标 ACK 并中断 Agent 通道 12 秒，页面 API 出现连接中断。恢复后续传，完成 ACK 丢失后安全重放。平台节点离线时历史和 ZIP 逐字节一致。 | 阿里云与 AutoDL 公网 HTTPS、代理上传限额和领取延时 |
| 基础模型 | 0.5B 固定 revision 训练后完成独立进程的基础/Adapter 对比生成。模型目录、缓存清单、分片索引校验和历史版本加载接入。1.5B 使用 CPU 分片夹具核对缓存边界，生产目录保持关闭。 | 1.5B 真训练、产物审计、换机重载、实测限制与发布确认。Windows 与 WSL 直连 Hugging Face 均超时。 |
| 个人和平台管理 | 两个独立账号验证节点、数据集、任务与下载的权限；检查一次性绑定、配额、排队取消、并发领取、失联保留槽位、停止接单、对账和训练/推理互斥。Chrome 验证平台接单控制、个人绑定、默认模型、算力选择与取消排队。原平台 Agent 离线后，以独立状态目录和新绑定的个人 Agent 在同一块 GPU 重载中央归档。 | 新建、释放 AutoDL 实例及不同 GPU 主机上的重载 |
| 部署和恢复 | 从已停止的真实训练夹具将 SQLite、数据、产物、日志备份并恢复到隔离目录。恢复后原账号的历史、Loss、日志和下载摘要一致，第二账号获得 404，CPU 产物审计通过。专项回归覆盖旧库显式备份迁移、保持旧去重键、磁盘不足、不同内容回传、归档意图后、两次文件发布之间及数据库提交前的故障恢复。 | 队友部署后在阿里云试恢复并记录存储容量、备份周期、RPO 和 RTO |

最终回归运行 458 项后端测试，通过 457 项，跳过 1 项既有可选测试。前端 135 项测试及生产构建通过，启动脚本语法和运行时 OpenAPI 引用及权限声明通过。回归复现 WSL 时钟回拨导致 SQLite 拒绝逆序的任务时间，状态写入现在用上一状态的时间作为下界，归档恢复专项覆盖该故障。

## 真实训练和换 Agent 的一组证据

- 任务 `f27aa78b-10bf-45e1-b9e8-c9ff896b4fb7` 使用 `Qwen/Qwen2.5-0.5B-Instruct@7ae557604adf67be50417f59c2c2f167def9a775`。BF16、batch 1、序列上限 128，RTX 3060 Laptop GPU，CUDA 12.8。两步训练用时约 20.08 秒，峰值分配约 1.05 GiB。
- 归档包含 2 条真实训练指标和 11 条投影日志。归档清单 SHA-256 为 `c5abd01beb193b3ab2355e87d01ae291fbd4494c89dffa73bea1088698ab7b83`。在线、离线和恢复后下载 ZIP 的 SHA-256 均为 `fcf02378e1a194cae474a2694e5f18e85507c1fdb97844806e4502905e24d7e0`。
- 新 Agent 使用同一 revision 的缓存重新加载 Adapter。基础模型和 Adapter 各生成 4 个 token。测试 fixture 只用于工程闭环。

## 复现入口

- 使用 `scripts/check_autodl_gpu.py --run-root <隔离运行目录> --cache-dir <已核验Hub缓存> --fresh-inference-node` 验证真实训练、断线和个人 Agent 复载。Agent 私有目录需要 Linux 原生权限，WSL 的 Windows 挂载目录可能不支持此要求。
- 停止上述夹具后运行 `scripts/check_autodl_restore.py <已完成GPU夹具目录> --run-root <隔离运行目录>` 验证备份和隔离恢复。
- 使用 `python -m unittest discover -s tests` 和前端 `npm test`、`npm run build` 回归。Chrome 验收先用 `scripts/serve_test_api.py --compute` 启动一次性回环夹具，再运行 `node scripts/check_autodl_browser.mjs`。测试入口的临时管理员授权只用于该隔离服务。
- 上线环境、验证步骤与剩余项见 [上线交接](../autodl-remote-compute-handoff.md)。
