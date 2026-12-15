# 2026-12-15 公网 HTTPS 验证

阿里云轻量应用服务器已对外提供 [LLMCloud 微调工作台](https://llmcloud.xyz/)。本次只更新文档，不改 API、数据库或服务配置。服务器当前运行的代码提交号未重新核实。

## 已验证范围

两条 A 记录均指向该实例公网地址，云防火墙已启用 TCP 80 和 443。服务器终端显示 Nginx 与 `llmcloud-cpu` 正在运行，回环健康检查正常。补齐缺失的站点配置后，`nginx -t` 通过。

| 公网请求 | 复查结果 |
| --- | --- |
| `https://llmcloud.xyz/` | 200，页面标题为「LLMCloud · 微调工作台」 |
| `https://llmcloud.xyz/api/v1/health` | 200，服务 LLMCloud，状态 ok，版本 0.1.0 |
| `https://llmcloud.xyz/openapi.json` | 200，响应类型为 application/json |
| 主域名与 www 的 HTTP 首页、www 的 HTTPS 首页 | 三者均返回 301，目标为 `https://llmcloud.xyz/` |

## 自动续期待复测

已执行启用 Certbot 定时器和安装 Nginx 重载脚本的命令。首次 `certbot renew --dry-run` 中，两个域名的 HTTP-01 请求均返回 403，公网响应包含阿里云备案拦截页。稍后访问两域名下不存在的 `/.well-known/acme-challenge/status-check`，均由 Nginx 返回 404。该结果说明此次请求已到达 Nginx，实际验证文件能否读取仍需模拟续期确认。

在阿里云服务器逐条运行以下命令，记录定时器状态、模拟续期及部署钩子执行结果。最后一条会在模拟续期成功后调用现有重载脚本。

```bash
sudo systemctl status certbot.timer --no-pager
sudo certbot certificates
sudo certbot renew --cert-name llmcloud.xyz --dry-run --run-deploy-hooks
```

若再次返回 403，先确认响应来自备案拦截页还是 Nginx，再分别核对云端接入状态或两个域名的 webroot 路径及读取权限。

## 业务验收

尚未通过正式域名复测登录、上传、训练及推理。按[上线交接](../autodl-remote-compute-handoff.md)接入 AutoDL，核对实际训练指标、归档与下载摘要，再验证释放实例后下载及换机重载。12 月 7 日的训练使用本地 RTX 3060，单独保留为 SSH 预览证据。
