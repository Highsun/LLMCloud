export function computeTarget(value) {
  if (!value) return undefined;
  return value === "platform" ? { kind: "platform" } : { kind: "personal", node_id: value };
}

export function computeAvailable(value, status) {
  if (!status) return false;
  if (value === "platform") return status.platform_allowed;
  return status.nodes.some((node) => node.kind === "personal" && node.id === value && !node.revoked);
}

export const executionLabels = {
  queued: "等待空闲 GPU",
  waiting_gpu: "等待 GPU 上线或开放接单",
  waiting_model: "等待模型准备",
  waiting_storage: "等待中央归档盘空间",
  assigned: "已领取，正在准备输入",
  training: "训练执行中",
  disconnected: "连接中断，等待原节点恢复",
  uploading: "正在回传结果",
  archiving: "中央正在审计并归档",
  archived: "已归档",
  failed: "执行结束",
};
