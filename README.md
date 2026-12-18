# AetherGuard — Steam 手机令牌 × AetherSwap 一体化安卓客户端

[![Release](https://img.shields.io/badge/release-v1.0.4-22B8CF)](https://github.com/pokoint/AetherGuard/releases/latest)
[![Wiki](https://img.shields.io/badge/Wiki-使用文档与教程-0EA5E9)](https://github.com/pokoint/AetherGuard/wiki)
[![Platform](https://img.shields.io/badge/Android-7.0--14%20(arm64--v8a)-10B981)](#源码构建指南)
[![License](https://img.shields.io/badge/License-MIT-94A3B8)](LICENSE)

**AetherGuard** 是一款集成了完整 **Steam 手机动态令牌管理（2FA / 交易确认）** 与 **真机内嵌 AetherSwap 自动挂刀/倒余额引擎** 的开源 Android 应用。所有核心逻辑与数据均运行和保存在手机本地，无需电脑常驻开机，即可随时随地完成令牌验证、市场确认、选品分析、BUFF 下单、Steam 上架、系统弹窗提醒以及进销存统计。

---

## 完整使用文档（GitHub Wiki）

详细图文参数说明、风控模型解析与进阶排查请查阅 **[AetherGuard Wiki](https://github.com/pokoint/AetherGuard/wiki)**（仓库内 [docs/wiki/](docs/wiki/Home.md) 同步保存完整镜像）：

| 文档页面 | 内容简介 |
| --- | --- |
| [首页与功能总览](https://github.com/pokoint/AetherGuard/wiki) | 项目架构、核心模块导航与 `v1.0.0` 正式版特性一览 |
| [安装与新手入门](https://github.com/pokoint/AetherGuard/wiki/Getting-Started) | 安装升级说明、通知权限授予、5 步新手引导全流程 |
| [Steam 令牌与安全指南](https://github.com/pokoint/AetherGuard/wiki/Steam-Guard-Guide) | 导入 `.maFile` / WinAuth、绑定新验证器、`eresult=29` 迁移与 PIN/防截屏锁 |
| [智能概率风控引擎](https://github.com/pokoint/AetherGuard/wiki/Risk-Engine-Guide) | 目标税后折扣率、波动风险系数、保本几率与亏损概率模型及参数建议 |
| [官方免费数据源配置](https://github.com/pokoint/AetherGuard/wiki/Data-Sources-Setup) | SteamDT & CSQAQ Key 申请、本机 IP 绑定、三端负载均衡与 429 自动容灾 |
| [7 天交易保护与系统通知](https://github.com/pokoint/AetherGuard/wiki/Trade-Protection-And-Notifications) | WebAPI 收货核对、`contextid=16` 防误卖、交易撤回监测与全场景顶部弹窗提醒 |
| [Clash / FlClash 代理池](https://github.com/pokoint/AetherGuard/wiki/Proxy-And-FlClash) | 混合端口探测、External Controller 节点切换与加密订阅解析 |
| [坚果云加密备份与排障](https://github.com/pokoint/AetherGuard/wiki/WebDAV-Backup-And-Diagnostics) | 坚果云 WebDAV 应用密码、AES-256-GCM 跨机恢复与脱敏诊断日志导出 |
| [常见问题汇总（Q&A）](https://github.com/pokoint/AetherGuard/wiki/FAQ) | Steam 429、BUFF 频率限制、免密支付、通知权限及备份连接疑难解答 |

---

## 核心功能一览

### 1. Steam 手机令牌与安全防护
- **多账号 TOTP 动态码**：支持导入 `.maFile`、WinAuth XML、`otpauth://` 链接及原始 Base64/Base32 `shared_secret`，支持账号密码直接在线绑定新验证器并保存撤销码；若账号已绑定过旧令牌（`eresult=29`），支持一键引导导入原 `.maFile`、使用 `Rxxxxx` 撤销码解绑重绑或前往 Steam 网页解绑后一键重试。
- **服务器时间自动校准**：自动与 Steam 服务器同步时间偏差，防止手机本地时间误差导致验证码失效。
- **市场挂单 & 交易确认**：展示交易/市场/登录待确认详情与饰品图标，支持市场挂单批量一键允许/取消（交易报价与敏感登录保留人工二次核对）。
- **隐私与启动保护**：支持 4–8 位 PIN 启动锁、切后台超时自动锁定、系统级防截屏遮罩（`FLAG_SECURE`）。
- **坚果云 WebDAV 加密云备份**：支持配置 AES-256-GCM 备份密码（PBKDF2 派生），将多账号令牌、备用码、会话及 AetherSwap 配置/记录自动或手动加密备份至坚果云。

### 2. 内嵌 AetherSwap 引擎（Chaquopy Python 3.12）
- **真机本地独立运行**：内置 Python 3.12 运行时与 FastAPI + SQLModel + SQLite 服务，由 Android 前台保活服务监听本地端口 `127.0.0.1:28472`。
- **双端凭证一键同步**：内置 Steam 与网易 BUFF 授权网页，自动校验 JWT `sub` 防串号，支持一键同步令牌三件套、Steam Cookie 与 BUFF 会话到 AetherSwap。
- **智能概率风控选品引擎（`smart_risk`）**：告别繁琐的多指标硬拦截，只需设置**目标税后折扣率**、**波动风险承受系数**与**保本/亏损概率门槛**，引擎自动结合 30 天日级对数波动率、14 天趋势漂移与回归锚定价格，实时测算每件饰品的**保本几率**与**亏损概率**，并支持一键试算实时候选列表。
- **Steam WebAPI 报价核对与 BUFF 限流智能冷却**：
  - 自动收货优先调用官方 `IEconService/GetTradeOffer`（JWT `access_token` 鉴权）核对报价物品，规避 `steamcommunity.com` 报价页面频繁 HTTP 429；
  - 缓存 BUFF 会话校验、记忆不支持的批量支付方式并支持在触发 BUFF 频率限制后自动进入可中断倒计时冷却，冷却结束自动恢复扫描购买。
- **7 天交易保护与异常撤回监测**：
  - 自动识别 CS2 `contextid=16` 及交易保护文案，处于 7 天保护期内的饰品禁止自动上架与手动标记出售；
  - 策略中心提供「允许购买受 7 天交易保护限制的商品」开关；后台定期比对库存变化，发现保护期内物品异常消失即标记为疑似撤回并移出成本统计。
- **全场景 Android 系统弹窗通知（Android 13+ 适配）**：
  - 支持任务完成/异常暂停、BUFF 报价自动收货、Steam 市场售出、新 Steam 令牌待确认（点击直达「确认」页）、7 天保护期倒计时结束、对方撤销交易、Cookie 失效及待支付提醒；
  - 在「设置/安全 → 系统通知与关键提醒」可一键检查授权状态、跳转系统通知设置并发送测试弹窗。
- **操作记录全链路核对与直达链接**：定期并支持手动一键同步 BUFF 手动购买/确认的订单，展示原币种与人民币折算双价，每一条记录均支持点击跳转 BUFF 商品页、Steam 市场页或对应库存页。
- **Clash / FlClash 代理池接入**：内置纯 Python Clash YAML / Base64 订阅解析（带 10 分钟缓存防频繁拉取），可直接探测并切换本机 FlClash（Mihomo）混合端口与节点组。
- **悬浮窗监控与后台运行**：控制台支持 Android 画中画悬浮监控卡片、后台挂机保活，以及系统文件选择器导出配置/日志。

### 3. 一体化错误诊断日志导出（脱敏）
- 内置 `AppLogger`，统一收集 Android 原生异常、WebView 前端报错、WebDAV 连接失败及 AetherSwap Python 引擎日志。
- 在「设置/安全 → 错误诊断与日志导出」中支持一键**选择目录保存**、**分享发送给开发者**或**复制摘要**，并在导出前自动将 `steamLoginSecure`、`sessionid`、`shared_secret`、API Key 及各类密码替换为 `[REDACTED]`。

---

## 新手快速上手（含首次启动引导）

首次打开应用时会自动弹出 **新手使用引导**（随时可点右上角「跳过引导」，之后也可在 **「设置/安全 → 重新查看使用引导」** 随时重新打开）：

1. **添加或恢复令牌**：点击底部「令牌」页右下角 `＋` 号，选择导入 `.maFile` / XML 文件，或直接用账号密码绑定新令牌；若之前备份过，可在「设置/安全」页从坚果云或本地备份文件恢复。
2. **开启系统通知权限**：首次启动或进入「设置/安全 → 系统通知与关键提醒」，确保授予通知权限并可点「发送测试通知」确认顶部弹窗正常工作。
3. **同步令牌并登录双端会话**：切换至底部「倒余额」页，先点击 **「一键同步当前账号到 AetherSwap」**，再分别点击 **「获取 Steam 会话」** 与 **「获取 BUFF 会话」** 登录对应账号（建议在 BUFF 安全设置内开启余额免密支付以实现全自动锁单付款）。
4. **配置免费行情数据源**：在「倒余额」页点击 **「一键自动引导获取双平台 API」**，按内置浏览器引导登录 SteamDT 与 CSQAQ 获取官方免费 Key，保存并开启多源负载均衡（使用 CSQAQ 前记得点击 **「立即绑定 CSQAQ 本机 IP」**）。
5. **设置选品策略并启动任务**：点击 **「进入完整控制台」**，在策略中心用**简易配置卡片**选好目标折扣比例、波动风险承受系数、保本几率与单件预算，回到仪表盘点击 **「启动任务」**。

---

## 坚果云 WebDAV 配置示例

1. 登录坚果云网页版 → 右上角账号 → **「账户信息」→「安全选项」→「第三方应用管理」→「添加应用」**，生成一个**应用专用密码**（切勿直接填坚果云登录密码）。
2. 在 App「设置/安全 → 坚果云 WebDAV 云备份」按如下格式填写：
   - **服务器地址**：`https://dav.jianguoyun.com/dav/SteamTokenBackup/steam_tokens.json`（也可自定义文件夹名与文件名，必须以 `https://` 开头并指向 `.json` 文件）。
   - **坚果云账号**：你的坚果云注册邮箱。
   - **应用密码**：刚才生成的第三方应用密码。
3. 先点击 **「保存设置」**，再点击 **「测试连接」**。若云端目录或文件尚未存在，首次备份时应用会自动通过 WebDAV 创建父目录并上传加密后的备份文件。

---

## 源码构建指南

### 依赖环境
- **JDK**：Java 17
- **Android SDK**：`compileSdk 34`、`build-tools 34.0.0`、`minSdk 24`、`arm64-v8a`
- **Gradle**：8.7（与 AGP 8.4.2、Chaquopy 17.2.0 配套）
- **Python**：3.12（供 Chaquopy 在构建阶段安装纯 Python 依赖）

### 构建步骤
1. 若使用本机独立 Python 3.12，可通过环境变量指定构建用 Python 路径（可选，默认自动查找 `~/.local/bin/python3.12` 或 `PATH` 中的 `python3.12`）：
   ```bash
   export CHAQUOPY_BUILD_PYTHON=/path/to/python3.12
   ```
2. 准备签名密钥（可选，不配置时默认使用 `~/.android/debug.keystore` 或本地签名配置）：
   ```bash
   export KEYSTORE_FILE=/path/to/your.keystore
   export KEYSTORE_PASSWORD=your_store_password
   export KEY_ALIAS=your_alias
   export KEY_PASSWORD=your_key_password
   ```
3. 使用 Gradle 构建 Release APK（或运行根目录一键脚本 `python3 build_std.py`）：
   ```bash
   cd android-project
   ./gradlew assembleRelease
   ```
   构建产物位于 `android-project/app/build/outputs/apk/release/app-release.apk`（`python3 build_std.py` 会自动输出为根目录 `AetherGuard.apk`）。

> **升级提示**：`v1.0.0-beta.2` 至 `v1.0.0` 及后续版本用户可直接下载安装 **v1.0.4 正式版 APK** 原地覆盖升级（同证书签名 `0dfa5215...`），数据自动保留；若手机此前安装过 `beta.1` 旧签名版本，请先通过坚果云或本地加密导出备份令牌数据，再**卸载旧包并全新安装**本版本。

---

## 常见问题（Q&A）

**Q1：Steam 市场提示 HTTP 429 频繁限流怎么办？**  
A：请在「倒余额」页配置 **SteamDT** 与 **CSQAQ** 两个官方免费 API Key，并开启「三端负载均衡 + 429 自动容灾」。若启用 CSQAQ 每次更换网络/代理 IP 后，请记得点一次 **「立即绑定 CSQAQ 本机 IP」**。必要时也可配合 FlClash 混合端口代理分担请求压力。

**Q2：为什么收不到任务完成、令牌确认或交易撤回的系统弹窗通知？**  
A：Android 13 及以上系统默认需要手动授予通知权限。请打开 **「设置/安全 → 系统通知与关键提醒」**，确认状态为「已开启」，或点击 **「授权 / 通知设置」** 与 **「发送测试通知」** 验证；同时建议在系统电池优化中将 `AetherGuard` 设为「无限制/允许后台高耗电」，避免锁屏后后台服务被杀。

**Q3：为什么有的饰品买了以后处于「7 天保护中」，控制台不让点出售？**  
A：根据 Steam 交易保护机制，处于 7 天交易保护期内（`contextid=16` 或带保护冷却描述）的 CS2 物品在保护解除前无法挂单或二次交易。App 已在前端与后端同时加锁防止误操作，倒计时结束时系统会自动发送「7 天保护期已结束」弹窗通知并解锁可售状态。如果保护期物品突然从库存和在售中同时消失，系统会弹出「对方已撤销交易」告警并将其移出成本统计。

**Q4：如何在策略中心屏蔽处于交易保护限制的商品？**  
A：进入控制台「策略中心」，顶部简易配置卡片中有 **「允许购买受 Steam 7天交易保护限制的商品」** 复选框。取消勾选后，选品和锁单流程会自动跳过包含交易保护/冷却标识的卖单。

**Q5：手机上用 Clash / FlClash 代理节点总测试失败是怎么回事？**  
A：由于 Python HTTP 客户端不直接解析 `vmess`/`vless`/`trojan`/`hy2` 等加密协议，请在手机上先打开 **FlClash** 等代理客户端开启 **本地混合端口（默认 `7890`）**，再回到 App 代理池点击「导入 Clash 订阅」或「探测 FlClash」。导入加密订阅时系统会自动把 `127.0.0.1:7890`（HTTP）加入节点列表首位由 FlClash 中继流量；如需在 App 内切节点，请在 FlClash 设置中开启 External Controller（默认 `127.0.0.1:9090`）。

**Q6：在 BUFF 网页上自己手动买了饰品，或手动确认了报价，操作记录没更新怎么办？**  
A：后台会定时同步 BUFF 购买历史；你也可以在控制台仪表盘点击 **「立即检查收货」**，系统会立即拉取 BUFF 最近订单记录、核对卖家报价、同步 CS2 库存以及保护/撤回状态。

**Q7：BUFF 下单时提示「免密支付失败」或「当前支付方式不可用」？**  
A：自动化购买推荐提前向 BUFF 余额充值并通过 **BUFF 安全中心开启小额/余额免密支付**，以免频繁弹出微信/支付宝扫码中断流程。若某一支付渠道受限，最新提示信息会附带 BUFF 当前接口返回的其他可用支付渠道供切换参考。

**Q8：之前坚果云测试连接提示 `Expected one of [OPTIONS, GET, HEAD, POST, PUT, DELETE, TRACE, PATCH] but was PROPFIND` 怎么办？**  
A：已修复。当前采用原生兼容的 `HEAD` + `OPTIONS` 探测与标准 Socket `MKCOL` 建目录，保存坚果云 `.json` 文件路径及应用密码后点击「测试连接」即可正常通过。

**Q9：导出日志或导出系统设置后文件保存在哪里？**  
A：在 Android 端导出配置、日志或错误诊断包时都会自动拉起 **系统文件选择器（SAF）**，由你亲自挑选保存目录（例如 `Download` 文件夹）并可直接分享到微信或 QQ。系统会自动将所有密码、Cookie、令牌私钥和 API Key 替换为 `[REDACTED]`。

**Q10：如何切换 AetherSwap 悬浮窗与后台运行？**  
A：进入 AetherSwap 完整控制台后，顶部协作栏与仪表盘均提供 **「悬浮窗」**（Android 画中画实时监控运行进度）与 **「后台运行」**（最小化并依靠前台通知栏持续运行）快捷按钮。

---

## 安全与开源声明

- 本项目完全开源（[MIT License](LICENSE)），代码与发行包中不包含任何硬编码账号、密码、令牌私钥、API Key 或远端数据收集逻辑。
- 请妥善保管自己导出的明文 `.maFile` 与备份解密密码，切勿将包含真实 Cookie 或密钥的文件上传至公开网络。
- Steam 市场交易及价格波动存在市场风险，请结合自身风险承受能力合理设置策略参数，遵守 Steam 及第三方交易平台的使用条款。
