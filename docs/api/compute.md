# 远端算力 HTTP 接口

启用 `COMPUTE_ENABLED` 与账户模式后，下列接口出现在运行时 `/openapi.json`。路径前缀为 `/api/v1`。沿用统一错误响应，账户接口使用会话 Cookie。Agent 绑定使用一次性码，后续请求使用节点专属 Bearer 令牌。[开发方案](../autodl-remote-compute-development.md)

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | /models | 返回已发布模型、固定 revision、默认标记以及训练参数限制 |
| GET | /compute/nodes | 当前账号可管理的节点、节点库存、平台就绪情况及配额 |
| POST | /compute/enrollments | 签发个人绑定码，管理员可签发平台绑定码 |
| PATCH | /compute/nodes/{node_id} | 开放或停止接单，空闲时可撤销或轮换令牌 |
| GET | /compute/platform-users | 管理员按用户名搜索普通账号及其平台 GPU 使用权限，支持 `username`、`offset` 和 `limit` |
| PATCH | /compute/platform-users/{user_id} | 管理员用 `{"allowed":true}` 或 `{"allowed":false}` 恢复或暂停普通账号权限 |
| POST | /compute/reconcile | 管理员用明确的节点及执行 UUID 对账，要求节点离线、已停接单、无归档意图 |
| POST | /tasks/{task_id}/cancel | 取消本人排队中的远端训练，重复取消返回 204 |
| POST | /agents/enroll | 消费一次性绑定码并返回节点凭据 |
| POST | /agents/heartbeat | 更新 Agent 协议、GPU、精度、固定模型库存及当前执行信息 |
| POST | /agents/claim | 返回当前执行或最早匹配训练。等待领取的推理优先，无作业返回 204 |
| GET | /agents/executions/{id} | 查询本节点执行状态及中央确认流偏移 |
| GET | /agents/executions/{id}/inputs/{kind} | 获取当前执行的 dataset 或 adapter，响应包含长度及 `X-Content-SHA256` |
| PUT | /agents/executions/{id}/streams/{kind} | 用 `X-Start-Offset` 和 `X-Content-SHA256` 提交 metrics 或 log 原始字节 |
| PUT | /agents/executions/{id}/files/{name} | 用逻辑键上传白名单产物。返回大小与摘要 |
| POST | /agents/executions/{id}/finish | 提交训练归档、受约束的推理结果或安全失败码 |

控制面 Agent JSON 上限为 64 KiB，文件和流使用原始字节与显式 `Content-Length`。每块流最多 512 KiB，每路流最多 32 MiB，训练产物合计 256 MiB。文件逻辑键包括 `manifest`、`training_config`、`metrics`、`adapter_weights`、`adapter_config`、`adapter_readme` 和 `tokenizer_*` 固定集合。服务返回确认的下一字节偏移。匹配的流块和完成请求可重放，间隙、不同字节、冻结后的新内容和当前状态冲突返回 409。训练的 `finish` 成功回执为 `{"archived":true}`，它对应已经提交的中央归档。

训练和推理可传 `compute_target`，支持 `{"kind":"platform"}` 或 `{"kind":"personal","node_id":"节点 UUID"}`。远端模式下旧训练请求默认平台 GPU，本机模式保留原派发。远端推理省略目标时沿用远端训练的目标，历史本机任务在远端部署上使用平台 GPU。完成的训练永远以自己的模型 ID 与 revision 进行下载审计和推理。任务状态枚举保持五种，任务详情新增可选 `execution`。排队取消保留 `FAILED` 与 `TASK_CANCELLED`，归档成功后状态才变为 `COMPLETED`。[训练 API](tasks.md) · [推理 API](inference.md)

默认关闭远端入口的 [任务 OpenAPI 导出](tasks.openapi.json) 包含共享 DTO。部署后从 `/openapi.json` 取得已启用路由、浏览器会话以及 Agent Bearer 声明。训练请求和回传态样例在 [任务示例目录](../examples/tasks/)。

平台 GPU 默认允许已登录账号提交任务。管理员可保存单个普通账号的权限，权限暂停后平台拒绝其新训练及推理请求，并暂停领取该账号已排队的训练。恢复权限后，仍在排队时限内的原任务可继续领取。节点已领取的执行可以完成及归档。
