---
name: hikvision-integration
description: 海康威视 iSecure Center（ISC）Artemis 开放平台对接技能（跨项目复用）：出站 HMAC 签名与官方 SDK 避坑、入站事件回调、事件订阅、数据同步任务、personId 派生与人脸/抓拍图处理、四层联调排障与上线清单。用户提到「对接海康」「海康门禁/刷脸/AI 事件」「ISC/Artemis 签名」「海康回调/事件订阅」「海康权限下发/personId」「hikvision」或排查 0x02401003、0x0240104b、0x09a05002 等海康错误码时使用。
---

# 海康 Artemis 开放平台对接

把「从零对接海康 ISC」收敛成一套可照做的流程。协议细节都在 `references/`，**动手前先读对应文件，不要凭记忆写签名或报文模型**。

## 先确认现场事实（没确认完不要写业务代码）

1. 对方是不是 iSecure Center（ISC）的 OpenAPI 网关，版本与网关路径前缀（有没有 `/artemis`）。
2. appKey / appSecret、接口权限白名单、**调用方出口 IP 白名单**（以容器实际出口 IP 为准）。
3. 实测事件码表（官方文档的码值不可信，必须现场实测）。
4. 回调推送**是否带 `x-ca-*` 签名头**（用 `scripts/hik-capture-sink.py` 抓一条真实推送看请求头）。
5. 官方 SDK `com.hikvision.ga:artemis-http-client` 能否取到（公网仓库没有，通常需内网镜像）。

完成判据：五项都有明确结论；未知项按 `references/ops.md` 的验证步骤先测出来。

## 执行流程

### 1. 定架构分层与包结构

按「协议适配层（openapi）→ 业务包 integration → 领域服务」单向依赖落包；海康报文 DTO 不直接进业务 Service，必须先转成业务命令对象。

读 `references/architecture.md` §1–3。

完成判据：目录与依赖方向符合模板，且没有反向 import。

### 2. 搭出站客户端

用官方 SDK 拿完整 HTTP 状态码；记住**业务失败是 HTTP 200 且 `body.code != "0"`**（通用客户端不重试业务失败，由业务层/任务层按错误码 `retryable` 决定）；HTTP 层只重试 HTTP 5xx 与网络异常（1s/3s/9s，默认 3 次）；`enabled` 默认 false 且启动时校验必填项；错误码集中映射并区分可重试 / 不可重试；写接口可能需要 `access_token`（2xx `msg` 含 `token` 时懒换发并重发一次，不占重试预算）。

读 `references/protocol.md` §1–7，用 `scripts/hik-api.sh` 做 L1–L3 直连验证。

完成判据：最轻只读接口（orgList）返回 `code="0"`；异常 message 同时带海康原始 code 与 msg。

### 3. 写入站回调

固定五段式：原始字节 + 头快照 →（按现场事实决定是否验签；当前参考实现因线上推送不带 `x-ca-*` 头已下线验签，靠网关按海康出口 IP 白名单兜底）→ 显式绑定租户 / 机构并注入服务身份 → 展平 + 按 eventId 幂等 → 调领域服务并**自己控制 HTTP 状态码**（200 / 400 / 500 有语义）。

读 `references/architecture.md` §5 与 `references/payloads.md`。

完成判据：抓到的真实报文能逐条展平；重复推送返回 200 且不重复处理；缺租户 / 下游失败返回非 200 让海康重投；抓拍图在回调线程内转存。

### 4. 接事件订阅

实现 `SubscriptionTargetProvider` 契约：先查后写、不自动退订、冲突不阻断整批、失败不阻断启动；加巡检补偿 Job；事件码列表走配置。

读 `references/architecture.md` §6。

完成判据：订阅注册结果落在明确状态里；新增事件码只改配置即可自动补订。

### 5. 搭同步任务（需要跨系统一致性时）

任务表 + 状态机 + 租约领取 + 两层重试（HTTP 层与任务层独立）+ personId 确定性派生（含代数）+ 补偿 / 告警 Job。

读 `references/architecture.md` §7。

完成判据：任务能落库、进程崩溃后可重领、永久失败与可重试失败分流正确、错误信息落海康原始码。

### 6. 人脸、权限与抓拍图

一人一张脸（所有写入成功路径收敛到同一清理入口）；人脸授权以人脸结果为准；照片 10KB–200KB JPG，源引用先分流；抓拍图在回调线程当场固化（换直链 → 下载 → 转存 → 校验 magic bytes）。

读 `references/architecture.md` §8–9。

完成判据：所有远端写入路径可回查验证；过期权限能回收；回退只降级不阻断报警。

### 7. 联调与上线验证

按 L1 网络 → L2 鉴权 → L3 路径契约 → L4 业务链路自下而上定位，不要一上来翻业务日志；上线前核对网关放行、IP 白名单、XXL-Job、应急开关。

读 `references/ops.md` 与 `references/pitfalls.md`。

完成判据：L1–L4 逐层验证通过；上线清单逐项打勾；`enabled=false` 能停掉全链路外呼且任务保留在 DB。

## 随技能工具

| 路径 | 作用 |
|---|---|
| `scripts/hik-api.sh` | Artemis 出站签名直连（`ping` / `call` / `token`），排障 L1–L3 用 |
| `scripts/hik-capture-sink.py` | 临时 HTTP 接收器，抓海康真实回调原文（body + headers 落盘） |
| `scripts/hik-person-id.sh` | personId 确定性派生（MD5 → UUID v3 位，支持代数），可与服务端实现对齐 |
| `assets/samples/face-event.json` | 门禁刷脸事件真实结构样例（占位符） |
| `assets/samples/ai-event.json` | AI 分析事件真实结构样例（占位符） |

## 参考文件

| 文件 | 读它的时候 |
|---|---|
| `references/architecture.md` | 搭架构与四个框架（出站 / 回调 / 订阅 / 同步）、人脸图片、配置项、落地清单 |
| `references/protocol.md` | 写签名、查官方 SDK 坑、错误码与重试映射、网关 token、入站验签 |
| `references/payloads.md` | 建模回调报文、字段拼法、真报文样例、抓拍图两种形态 |
| `references/ops.md` | 现场联调四层定位、日志、上线清单、应急开关、高频问题 |
| `references/pitfalls.md` | 动手前过一遍已知坑清单（27 条，按根因分类） |

## 一句话记忆版

> **出站靠官方 SDK 拿状态码；入站靠原始字节与 HTTP 状态码语义；订阅靠「先查后写 + 不退订 + 巡检」；
> 同步靠「任务表 + 租约 + 退避 + 代数」；personId 自己生成；事件码现场实测；
> 图片当场转存；回调无登录态要显式给租户。**
