# 已知坑清单（根因级）

> 动手前先过一遍。每条都标注了「后果」与「去哪看」，便于直接跳到解决方案。

## 五条「非共识」的现场事实

先记这五条，它们与官方文档口径相悖，都是真实代价换来的，**新项目必须先验证再依赖**：

| # | 事实 | 应对 |
|---|------|------|
| A | 线上事件订阅推送**可能不带任何签名头**（没有 `x-ca-timestamp` / `x-ca-signature` / `x-ca-key`）；当前代码回调入口已因此下线验签与 Content-MD5 校验，`HikvisionCallbackVerifier` 保留可接回 | 抓一条真实推送看请求头；若确认不带，回调不验签，**必须用网关按海康出口 IP 白名单**（无鉴权回调的唯一安全边界） |
| B | 门禁事件 `data.ExtEventPersonNo` 在普通门禁设备上常为 `"0"` | **双键匹配**：先按 `hik_person_id` 查，再按 `id_card` 查（`IdNum` 需 trim） |
| C | 海康给的图片地址**会过期**（带 digest 的 `imageUrl` / 相对 `picUri`） | **回调当场固化**：换直链 → 下载 → 转存附件服务 → 回填平台地址 |
| D | 海康要求回调 **5 秒内返回 200** | 回调只做必要的落库与一次同步调用；耗时补偿交给巡检 Job |
| E | 海康事件投递是 **at least once** | 按 `eventId` 去重 + 定时拉取门禁事件对账补偿 |

---

## 27 条根因级坑

### 协议与官方 SDK

| # | 坑 | 后果 | 依据 |
|---|----|------|------|
| 1 | 官方 SDK 的 String 重载**丢掉 HTTP 状态码** | 重试策略与错误码映射失效 | `protocol.md` §2.4 坑一 |
| 2 | 官方 SDK 超时是**全局静态且首次调用即缓存** | 改超时配置不生效（必须重启） | `protocol.md` §2.4 坑二 |
| 3 | SDK 的 `SignUtil` 把**所有 `x-ca-*` 头**都算进签名 | 入站验签永远对不上 | `protocol.md` §2.4 坑三 |
| 4 | SDK 信任所有证书但**靠 host 前缀触发** | 传裸 host 时报 PKIX，排查方向跑偏 | `protocol.md` §2.4 坑四 |
| 5 | `ServiceException(code, detail)` 的 detail **进不了 message** | 错误信息丢失 | `protocol.md` §5.3 |
| 6 | 调试脚本与 SDK **签名实现不同源**（nonce 生成两次） | 脚本必挂 `0x02401003` | `protocol.md` §2.3 / §2.7 |
| 10 | 空 body 时**不签 Content-MD5**，多签一段必挂 | `0x02401003` | `protocol.md` §2.3 |
| 11 | 写接口（人员/人脸）额外要 `access_token` 头，2xx 响应 `msg` 含 `token` 时懒换发并重发一次（不占重试预算） | 查得到人、删不掉人 | `protocol.md` §4 |
| 17 | **业务失败是 HTTP 200 + `code != "0"`**，不是 HTTP 4xx | 只看 HTTP 状态码会漏掉全部业务错误 | `architecture.md` §4.2、`protocol.md` §5.1.2 |
| 18 | 官方 SDK 的 `Method.DELETE` **不携带请求体** | 需要 body 的删除接口走不通（走 POST） | `protocol.md` §4.1 |
| 22 | 海康 `data` 字段可能是**裸字符串或数字** | 直接 `convertValue` 抛异常 | `protocol.md` §5.1.2、`architecture.md` §4.2 |

### 报文与回调

| # | 坑 | 后果 | 依据 |
|---|----|------|------|
| 7 | 推送报文是**三层嵌套**（`method` → `params.events[]` → `data`） | 扁平 DTO 把每条推送都判成「报文不合法」 | `payloads.md` §1–3 |
| 8 | 抓拍图地址**带 digest 会过期** / `picUri` 相对地址不可访问 | 大屏裂图 | `payloads.md` §7 |
| 9 | 摄像头 `indexCode` 与门禁 `acsDevIndexCode`/`doorIndexCode` 是不同标识 | 报警关联不上责任部门 / 权限静默失效 | `architecture.md` §1.3、`payloads.md` §3.2 |
| 15 | 回调没有登录态，**不显式给租户/机构就是 500** | 事件一条都落不进来 | `architecture.md` §5.3 |
| 25 | 海康**投递是 at least once** | 必须 `eventId` 去重 + 定时拉取对账 | `architecture.md` §5.4、`ops.md` §1 |
| 26 | 海康要求回调 **5 秒内 ACK** | 处理慢 → 海康侧积压并重投 | `architecture.md` §7.10、`ops.md` §1 |
| 27 | 消息中心对 AI 报警**不做重复抑制** | 幂等责任必须落在接入侧 | `architecture.md` §5.4 |

### 人员、同步与权限

| # | 坑 | 后果 | 依据 |
|---|----|------|------|
| 12 | 海康**删除人员是软删除**，personId 不释放 | 删掉再用同号建人报「已存在」 | `architecture.md` §7.7 |
| 13 | personId 被回收站占用后，需**换代数**重派生 | 任务重试永远撞同一个 ID | `architecture.md` §7.7 |
| 14 | 事件退订接口**只认 eventTypes 不认 eventDest** | 退订波及同 appKey 下别的系统（所以不自动退订） | `architecture.md` §6.2 |
| 16 | 人脸照片**只接受 10KB–200KB 的 JPG** | 人员同步失败或人脸单独失败 | `architecture.md` §8.2–8.3 |
| 19 | `@Transactional` 方法**自调用不走 Spring 代理** | claim 与 ack 不在同一事务，任务状态脏 | `architecture.md` §7.4 |
| 20 | 拼错误后缀前**先给后缀预留列宽** | `data too long` 回滚整个事务，任务永远卡在 RETRY | `architecture.md` §7.5 |
| 21 | 可重试判定**不能用 `msg.contains("5")`** | 「5 条记录」「端口 8501」被误判可重试 | `architecture.md` §7.5 |
| 23 | `photo_url` 有 **URL 与附件 id 两种形态** | 混用导致人脸从未下发成功 | `architecture.md` §8.1 |
| 24 | 海康 `person/batch/add` **没有 `faces` 字段**（照片被静默丢弃）；建人必须用 `person/single/add`（带 faces） | 人建出来了但刷脸过不了闸机 | `architecture.md` §8.4、`protocol.md` §1 |

> `HikSyncResultCode` 的 `retryable` 标记与映射以 `protocol.md` §5.2 为准；
> 任务层 `fromMessage` 反查不到错误码枚举时按**不可重试**处理。

---

## 现场排查最容易卡住的三个判据

1. **签名对不上**：海康在 `0x02401003` 的 `msg` 里会原样回显它重建的 StringToSign，
   与 `HIK_SIGN_DEBUG=1` 打印的逐行对比：一致查 AK/SK 配套 / CRLF / 尾部空格；
   不一致查头值来源（nonce/timestamp 是否生成两次、是否多带 Accept、是否多算 Content-MD5）。
2. **路径不对**：看到 `0x0240104b`（api url error）说明**签名已经通过**，
   立刻停止排查 AK/SK 与证书，只查路径前缀。
3. **图片裂图**：新的能取、老的取不到 ⇒ 过期；连刚推来的都取不到 ⇒ 地址/服务本身的问题，
   不是过期（`HTTP 000` = 网络不通）。
