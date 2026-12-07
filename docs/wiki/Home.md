# AetherGuard 官方文档中心（Wiki）

欢迎使用 **AetherGuard v1.0.0**。本应用将 **Steam 手机动态令牌（2FA / 交易确认）** 与 **本地内嵌 AetherSwap 自动挂刀/倒余额引擎（Python 3.12）** 深度整合于同一台 Android 设备中，所有密钥、Cookie、交易日志与收益账本均保存在本机私有沙盒，断网或后台熄屏亦可依靠 Android 前台保活服务持续监控收发货、交易保护倒计时与令牌确认提醒。

---

## 文档导航目录

- **[安装与新手入门](Getting-Started.md)** — 安装包升级说明、Android 13+ 通知权限与后台保活设置、5 步首次使用引导
- **[Steam 令牌与安全指南](Steam-Guard-Guide.md)** — 导入 `.maFile` / WinAuth / `otpauth://`、账号密码在线绑令牌、`eresult=29` 已有令牌解绑迁移、PIN 启动锁与防截屏
- **[智能概率风控引擎](Risk-Engine-Guide.md)** — `smart_risk` 概率风控详解：目标税后折扣率、波动风险承受系数、30 天对数波动率、保本几率与亏损概率模型
- **[官方免费数据源配置](Data-Sources-Setup.md)** — SteamDT & CSQAQ 双官方免费 API 申请与配置、CSQAQ 本机 IP 绑定、三端负载均衡与 429 自动容灾
- **[7 天交易保护与系统通知](Trade-Protection-And-Notifications.md)** — `contextid=16` 保护期识别、WebAPI 收货核对、交易撤回监测、全场景系统弹窗通知说明
- **[Clash / FlClash 代理池](Proxy-And-FlClash.md)** — 手机端 FlClash（Mihomo）本地混合端口与 External Controller 配置、Clash 订阅解析与节点切换
- **[坚果云加密备份与排障](WebDAV-Backup-And-Diagnostics.md)** — 坚果云应用密码申请、AES-256-GCM 加密备份/跨机恢复、一键导出脱敏错误诊断包
- **[常见问题汇总（Q&A）](FAQ.md)** — HTTP 429、BUFF 频率限制自动冷却、免密支付、通知不弹窗、交易保护与 WebDAV 问题排查

---

## 整体运行架构

```text
Android App (AetherGuard)
├── Steam 令牌界面（WebView + Java 原生加密存储）
│   ├── 离线 TOTP 30 秒动态码（Steam 服务器校时）
│   ├── 市场挂单 / 交易报价 / 登录确认（支持点击系统通知直达）
│   └── AES-256-GCM 本地 & 坚果云 WebDAV 加密备份
└── AetherService 前台服务（Chaquopy Python 3.12 @ 127.0.0.1:28472）
    ├── FastAPI 控制台（支持画中画悬浮窗与后台挂机）
    ├── 智能选品风控（smart_risk）+ SteamDT / CSQAQ / Steam 三源负载均衡
    ├── BUFF 自动锁单下单 + 可恢复频率限制冷却
    ├── Steam WebAPI 报价核对收货 + CS2 7 天交易保护 & 撤回监测
    └── 后台实时监控器（新令牌确认 / 保护期结束 / 交易撤回 / 任务结束 → 系统弹窗提醒）
```

> **版本提示**：`v1.0.0` 为首个正式发行版本，与 `v1.0.0-beta.2` ~ `beta.5` 使用同一签名证书（SHA-256 `0dfa5215...`），支持直接下载覆盖升级；如仍在运行 `beta.1` 旧签名版本，请先通过坚果云或本地加密备份导出数据，再卸载重装。
