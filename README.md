# Google VPS · 流量观测台

基于 **GCP Cloud Monitoring 官方出站计量** + **GitHub Actions OIDC 无密钥定时采集** + **GitHub Pages** 构建的三地（台湾 / 香港 / 新加坡）出站流量观测台。

## 核心特性

- **官方出站口径**：直接查询 GCP Cloud Monitoring `compute.googleapis.com/instance/network/sent_bytes_count`，与 GCP Standard Tier 每地区每月 200 GiB 免费出站口径一致。
- **切区不断更**：采集由 GitHub Actions 每小时自动执行，无论当前哪台节点开机或全部冷备关机均持续更新。
- **零静态私钥 & 零隐私泄露**：通过 GCP Workload Identity Federation (GitHub OIDC) 换取临时只读令牌（仅 `monitoring.viewer` + `compute.viewer`）；公开仓库中仅包含各地区累计流量数字与运行状态，不含任何 IP、域名、UUID 或密钥。
- **双主题与多月归档**：支持深色 / 浅色模式切换、按月归档查看、日均速率与月末消耗预测、三地独立 200 GiB 额度进度以及历史快照台账。
