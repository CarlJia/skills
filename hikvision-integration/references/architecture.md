# 分层架构与四大框架

> 动手搭工程时的模板：平台认知、分层与包结构、四个框架（出站调用 / 入站回调 / 事件订阅 / 数据同步）、
> 人脸与图片、配置项、落地清单。类名与路径是参考实现（`tiji-business-process`）的写法，
> 新项目按自己的包名改即可 —— **结构照抄，类名随意**。

---

## 1. 平台认知：先搞清楚对方是什么

对接之前必须建立的五个认知，缺一个都会在联调期返工。

### 1.1 对方是「平台 + 网关」，不是一个 REST 服务

海康 iSecure Center（ISC）是综合安防管理平台，对接的是它暴露的 **OpenAPI 网关**：

```
https://<isc-host>/artemis/api/<模块>/<版本>/<资源>/<动作>
```

`/artemis` 是网关前缀。**不同现场的前缀可能不一致**（有的实例只认无前缀路径），
路径常量写死前必须现场用 `scripts/hik-api.sh` 逐路径试（`references/ops.md` §1 L3）。

### 1.2 双向链路是两套东西，别混

| 方向 | 谁发起 | 鉴权 | 代码位置 |
|------|--------|------|----------|
| **出站** | 我方调海康（同步人员、下发权限、查事件） | appKey/appSecret HMAC 签名 | 业务包 `integration/hikvision/` |
| **入站** | 海康推我方（刷脸事件、AI 报警） | **当前实现不验签**（线上推送不带 `x-ca-*` 头，靠网关 IP 白名单，见 §5.1） | 独立 `openapi/` 包 |

出站放在**业务包**（它服务于业务领域），入站放在**独立的 `openapi` 包**（协议接入层，与业务无关）。
这个分层决定可迁移性。

### 1.3 五类「indexCode」是最大的混乱源

海康到处是 `indexCode`，但**互不相通**，填错通常不报错、只是静默失效：

| 标识 | 用途 | 从哪来 |
|------|------|--------|
| `personId` | 人员唯一标识 | **我方生成**（32 位 UUID），不是海康分配 |
| `acsDevIndexCode` | 门禁**设备**（权限下发目标） | `POST /api/resource/v2/acsDev/search` |
| `doorIndexCode` | 门禁**点**（门） | 门禁点列表 |
| `cameraIndexCode` | 摄像头 | `POST /api/resource/v2/camera/search` 的 `indexCode` |
| `orgIndexCode` | 组织 | `POST /api/resource/v1/org/orgList` |

- 权限下发必须用 **`acsDevIndexCode`（门禁设备）**，不是 `doorIndexCode`（门禁点）。
  填错时 `auth_config/add` 仍返回 `success` 并给出 taskId（异步配置单受理），
  但配置单 `failedNum > 0`，权限根本没下发 —— 「接口成功但现场开不了门」的典型来源。
- 摄像头的 `indexCode` 要填进平台的视频配置（如 `video_sn`）才能被 AI 报警匹配到责任部门。
  填成 `parentIndexCode`（上级一体机）会静默失效：报警入库但没有责任部门。

### 1.4 事件码没有权威默认值，必须现场实测

海康的事件类型码是**平台实例/版本自己的码表**，文档口径不可信：

- 官方文档写「人脸识别成功 = 196608/196609」，现场实测是 **196893**
  （`eventName=acs.acs.eventType.successFace`）；
- AI 分析事件域（进入区域、区域入侵、烟火检测…）**不在门禁事件查询接口里**，
  只能靠抓真实推送报文读 `eventType`。

结论：任何新项目、任何新现场，第一件事是拿一份**实测事件码表**，并把它做成
「配置项 + 巡检自动补订」，不要硬编码进代码。见 §6。

### 1.5 personId 必须由我方生成，不能用业务主键

不同业务实体（如学生 / 家长）在海康侧**共用一张人员资源表**。直接拿业务自增主键当 personId 会撞号
（实体 A #1 和实体 B #1 都是 `"1"`）→ 互相覆盖人员信息。

规则：**personId = 确定性派生的 32 位十六进制 UUID**，由业务主键 + 人员类型 + 代数派生。
同一个代数必须永远派生同一个 personId，否则重试会在海康留下本地查不到、也删不掉的孤儿人员。
见 §7.7。

---

## 2. 全景架构与三条依赖方向

```
领域服务层（业务包）
  人员档案 / 关系 / 进出记录 / 报警关联
  ← 只依赖「命令对象」，不依赖任何海康协议细节
        ▲                                  │
        │ 命令对象（domain command）        │ 领域事件
        ▼                                  ▼
编排层（业务包内，integration + sync）
  出站客户端封装 / 同步任务框架 / 权限下发 / 人脸下发
        ▲                                  │
        │ 平台 DTO（协议模型）              │ 平台 DTO
        ▼                                  ▼
协议适配层（独立包 openapi / integration.hikvision）
  签名与验签 / 事件订阅 / 报文解析与展平 / 错误码映射
        ▲                                  │
        │ HTTP + HMAC-SHA256               │ HTTP 推送
        ▼                                  ▼
海康 iSecure Center OpenAPI 网关
```

**三条不可动摇的依赖方向**：

1. `协议适配层 → 编排层 → 领域服务层`，**禁止反向依赖**。
   海康报文 DTO 绝不允许直接进业务 Service，必须先转成业务命令对象。
   理由：报文结构是海康的、字段随时会变；业务契约是自己的，不能被上游拖动。
2. `openapi`（入站）**不 import 业务包**，只定义 `SubscriptionTargetProvider` 契约；
   由各接入域自己实现声明「订哪些事件码、推到哪个地址」。
3. 出站客户端在**业务包**内（`integration/hikvision`），因为它服务于具体业务领域
   （同步人员、下发权限），与业务表结构强相关。

---

## 3. 目录模板与包结构

### 3.1 目录模板

```
<root>/
├── <domain>/                          # 业务域
│   ├── controller/ service/ entity/ dto/ vo/ query/ mapper/ constant/
│   └── integration/
│       └── <vendor>/                  # ★ 出站客户端：协议细节只出现在这里
│           ├── VendorClient.java      # 通用客户端：签名 + HTTP + 错误码映射
│           ├── VendorProperties.java  # @ConfigurationProperties
│           ├── <Domain>Client.java    # 业务客户端：人员 / 权限 / 事件
│           ├── dto/                   # 平台请求/响应 DTO
│           └── util/                  # 图片加载、ID 派生等
│   └── sync/                          # ★ 同步任务框架（跨系统一致性需要时才建）
│       ├── SyncService.java
│       ├── SyncTask.java
│       ├── SyncTaskExecutor.java
│       ├── RetryPolicy.java
│       └── IdGenerator.java
│
└── openapi/                           # ★ 入站协议接入层（与业务域并列，不 import 业务包）
    ├── callback/                      # 验签基建
    │   ├── VendorCallbackVerifier.java
    │   └── VendorSigner.java
    ├── event/                         # 事件订阅基建（与具体接入域无关）
    │   ├── service/
    │   │   ├── SubscriptionTargetProvider.java   # 契约
    │   │   ├── EventSubscriptionService.java
    │   │   └── EventSubscriptionRegistrar.java   # 启动注册器
    │   ├── integration/<vendor>/VendorEventSubscriptionClient.java
    │   ├── dto/                       # 订阅请求/响应 DTO
    │   ├── job/EventSubscriptionJob.java          # 巡检补偿
    │   └── enums/SubscriptionOutcome.java
    │
    └── <access-domain>/               # ★ 具体接入域：一个域 = 一类回调
        ├── controller/                # 回调入口
        ├── dto/                       # 协议模型（按海康真实报文结构建模）
        ├── converter/                 # 协议模型 → 业务命令对象
        ├── service/                   # 幂等、租户绑定、业务处理
        ├── util/                      # 展平、字段提取、身份绑定
        └── subscription/              # 本域的 SubscriptionTargetProvider 实现
```

### 3.2 关键约定

- `openapi` 里的**报文 DTO 不能直接进业务 Service**，必须经 `converter` 转成业务命令对象。
  目的：让依赖只有「`openapi` → `<domain>`」一个方向，两个包不互相 import。
- 新增订阅目标**只需加一个 `SubscriptionTargetProvider` 实现类**，不必改注册器。
  注册器靠 `List<SubscriptionTargetProvider>` 自动收集，`@Order` 决定顺序。
- 日志统一带 tag（`[HikvisionClient]` / `[HikSyncTask*]` / `[XxxCallback]` / `[HikSub:<域>]` 等），
  排障靠 tag 过滤，见 `ops.md` §3。

---

## 4. 框架一：出站调用

### 4.1 三个类的职责切分

| 类 | 职责 | 不该做的事 |
|----|------|-----------|
| `VendorClient`（通用） | 签名、HTTP、超时、响应解包、错误码映射、异常构造、日志 | 不知道任何业务语义 |
| `<Domain>Client`（业务） | 组装业务请求体、调用通用客户端、把平台 DTO 转成领域语义 | 不碰签名与 HTTP 细节 |
| `VendorProperties` | 全部配置项 + 启动校验 | 不含业务开关以外的东西 |

### 4.2 通用客户端必须做的事

```java
public HikApiResponse post(String apiPath, Object body) {
    // 1) 守门：enabled != true 直接抛 HIK_NOT_ENABLED（WARN：海康同步未启用，拒绝外呼）
    // 2) 构造官方 SDK Request（拿到完整 statusCode，不要用 String 重载）
    // 3) 执行，DEBUG 记录 method/apiPath/statusCode/duration/requestId
    // 4) 按 HTTP 状态码分流：
    //      - 2xx：解析成 HikApiResponse 直接返回（不重试业务失败！）
    //            若 msg 含 "token"（如 0x09a01004 "Token is invalid."）→ 换 token 后重发一次
    //      - 4xx：立即抛 toServiceException(response)（不重试）
    //      - 5xx / 网络异常：按 BACKOFF_MS={1000,3000,9000} 重试，次数 maxRetries（默认 3）
    //            5xx 重试耗尽优先按响应体里的海康码映射，否则 HIK_HTTP_ERROR；
    //            网络异常耗尽抛 HIK_CONNECTION_ERROR
    // 5) 返回的 HikApiResponse.code 为字符串（成功 = "0"），由业务客户端判断：失败时抛
    //    toServiceException(response) / HikSyncException，异常 message 带海康原始 code 与 msg
}
```

要点：

- **守门开关放在最前面**。日志固定打 `海康同步未启用，拒绝外呼`，现场一眼看出是配置没开。
- 外呼成功路径的结构化日志是 **DEBUG** 级别：`method=POST apiPath=... status=200 duration=132ms requestId=xxx`；
  排障看外呼详情要开 DEBUG，失败路径（`海康调用失败` / `外呼异常`）是 WARN。
- **业务失败（HTTP 200 且 `code != "0"`）不在通用客户端里抛异常，也不重试** ——
  由业务层（如 `HikPersonClient` / `HikSyncService`）判断并决定换代/记错误/是否交给任务层重试。
- 错误码映射表（海康 hex → 我方码）集中在**一处**：`HikSyncResultCode.fromHikCode(hex)`；
  反查用 `fromMessage(detail)`（最长前缀匹配）。

⚠️ **业务失败不是 HTTP 4xx**：海康业务错误一律 HTTP 200，错误在 body：

```json
{ "code": "0x02401003", "msg": "Invalid Signature", "requestId": "..." }
```

判定链必须是：**HTTP 状态码 →（2xx 才看 body）→ `body.code != "0"` → 业务失败**。
`code` 是**字符串**（`"0"` 表示成功，不是数字 `0`），判成功用 `"0".equals(code)`。

⚠️ **`data` 字段形态不统一**：部分平台成功时 `data` 是**裸字符串**（`"data":"1"`）或数字，
直接 `objectMapper.convertValue(data, Xxx.class)` 会抛 `no String-argument constructor`，必须先分型再转。

### 4.3 业务客户端的两种典型形态

```java
// 形态 A：一次一资源（人员新增，路径是 single/add，不是 batch/add）
public PersonAddResponse addPerson(PersonAddRequest req) {
    HikApiResponse resp = client.post("/artemis/api/resource/v1/person/single/add", req);
    if (!resp.isSuccess()) { /* 按 hex 码处理：0x09a05002 / 0x09a05206 人员已存在 → 回查可见性 */ }
    return toPersonAddResponse(resp.getData());       // data 可能是 Map / 裸 String / Number，先分型
}

// 形态 B：先查后写（人脸新增/更新 —— 海康侧存在性判断）
public FaceResult syncFace(String personId, byte[] photo) {
    FaceIdDetail existing = queryFaceIdDetail(personId);   // 三态：faceId / 全部 faceIds / errorMessage
    if (existing != null) {
        updateFace(existing.faceId, photo);
        enforceSingleFace(personId, existing.faceId);      // ★ 一人一张脸：所有路径收敛到同一清理入口
    } else {
        addFace(personId, photo);
    }
}
```

⚠️ 删人 / 删脸接口的「不存在」语义代码里**只认文案不认码**：msg 含
`not exist` / `no such` / `not found` / `不存在` / `已删除` / `无此` 时按成功处理（幂等删除）。

⚠️ 「回查发现已有人脸才顺手删旧脸」是错的：海康允许同一人员登记多张人脸，每张都能独立 1:N 开门。
每一条人脸写入成功的路径都必须收敛到**同一个清理入口**。见 §8.5。

### 4.4 出站框架的关键设计决策

| 决策 | 理由 |
|------|------|
| 用官方 SDK 而不是自研签名 | 自研签名长于打补丁，每次都要人工核对协议细节 |
| 不碰 SDK 的 String 重载 | 会丢 HTTP 状态码，重试策略与错误码映射都依赖它 |
| 超时在 Bean 构造器里写进 SDK 静态字段 | SDK 的静态配置首次调用即冻结 |
| 业务客户端与通用客户端分离 | 换厂商只换通用客户端；换业务只换业务客户端 |
| `enabled` 默认 false + 启动校验 | 现场配置未完成时不得误触发真实外呼 |

### 4.5 两层重试（必须分清）

| 层 | 范围 | 触发条件 | 退避 |
|----|------|---------|------|
| **HTTP 层** | 单次 API 调用内（`HikvisionClient.send`） | 仅 HTTP 5xx、网络异常、空响应（**不含业务码非 0**；4xx 立即失败） | 1s / 3s / 9s，次数 `max-retries`（默认 3） |
| **任务层** | 跨进程、跨重启（`HikSyncTaskExecutor`） | 任务执行结果为「可重试失败」：异常 cause 链里的 `ServiceException` 文案能经 `HikSyncResultCode.fromMessage` 反查到枚举且 `retryable=true`，或 cause 是 `IOException`（**反查不到枚举按不可重试**） | 1s / 3s / 9s（写进 `next_retry_at`），`MAX_RETRIES=3` |

**两层上限独立**。不要合并成一层 —— HTTP 层重试耗尽后，任务层还有机会再试，
能扛住「海康短暂不可用」而不需要用户重试。

**token 失效换发不占重试预算**：HTTP 2xx 且 `msg` 含 `token`（`msg.toLowerCase().contains("token")`，
现场如 `0x09a01004` "Token is invalid."）才 `refreshAccessToken()`（同步 + 双检，直接 POST
`/api/v1/oauth/token` 且**不带旧 access_token 头**），随后 `attempt--` 重发一次；
TTL 取 `data.expires_in` 后 `Math.max(ttl - 60, 60)` 秒，缺省兜底 600 秒。

⚠️ 官方 SDK 的 `Method.DELETE` **不携带请求体**（底层 `httpDelete` 没有 body 形参）。
需要 body 的删除语义走 POST（海康权限删除接口本身就是 POST）。

---

## 5. 框架二：入站回调

### 5.1 一次回调的五段式

```
① 读原始字节（同时快照请求头）并打 INFO 完整报文（截断 8000 字符）
② 验签：当前代码已下线（见下），直接跳过
③ 绑定租户与机构（回调没有登录态！不显式给 → 直接失败）
④ 解析报文 → 展平成「一条事件 = 一条记录」→ 幂等去重
⑤ 调领域服务（传业务命令对象）→ 按语义返回 HTTP 状态码
```

⚠️ **当前实现（2026-11-03 起）两个回调入口都不做验签**：线上 ISC 事件订阅推送不带任何
`x-ca-timestamp` / `x-ca-signature` / `x-ca-key` 头，保留验签会把每一次合法推送判成 401，
项目已把验签与 Content-MD5 校验从入口摘掉（`HikvisionCallbackVerifier` 类仍保留，可随时接回）。
现在的安全边界只剩：**网关 / Nginx 按海康平台出口 IP 白名单** + 业务侧 `eventId` 幂等。
新项目务必先验证现场是否带签名头（用 `scripts/hik-capture-sink.py` 抓一条真实推送看请求头），
再决定启用验签还是走 IP 白名单，别一上来就删验签代码。

### 5.2 HTTP 状态码必须有语义

海康凭 **HTTP 状态码**决定是否重投：

| HTTP | 含义 | 对方行为 |
|------|------|---------|
| 200 | 已受理（含幂等命中） | 不重投 |
| 400 | 报文不合法（解析不出事件 / 缺 eventId / 缺租户机构——AI 回调缺租户/机构返回 400） | 不会因重投变好 |
| 500 | 下游处理失败 / 刷脸回调缺 `face-event-tenant-id`/`org-code` / 处理抛异常（AI 回调中对 `retryable=true` 的 `ServiceException`） | **重投**（已处理过的事件靠幂等挡住） |

两个回调的响应体形态不同：
- 刷脸回调（`/api/pickup/callbacks/face-event`）返回 `R<Boolean>`：`true` = 至少一条事件处理成功；
- AI 回调（`/api/hikvision/callbacks/ai-event`）返回 `R<AiIngestResult>`：
  `{ forwarded, duplicated }` 为本次转发条数 / 幂等忽略条数。

⚠️ 很多框架（如 BladeX）的全局异常处理会把业务异常转成 HTTP 200 + body.code，
那样对方会误判成功而不重投 —— **回调控制器必须自己控制状态码**（用 `ResponseEntity` 返回）。

### 5.3 租户绑定：回调没有登录态

海康回调不携带任何登录信息。多租户架构下必须显式配置：

```yaml
hikvision:
  face-event-tenant-id: "<租户ID>"
  face-event-org-code: "<机构编码>"
  ai-event-tenant-id: "<租户ID>"
  ai-event-org-code: "<机构编码>"
```

漏配的后果直接体现在 HTTP 状态码上：

- 刷脸事件 → 租户插件抛「请求未授权」→ **500**（事件一条都落不进来）
- AI 事件 → 「未配置租户/机构」→ **400**

### 5.4 幂等

幂等键用**对方的事件 ID**（`eventId`）。报文里没有该字段 → 拒收（400）。

| 场景 | 实现 | 说明 |
|------|------|------|
| 需要长期留痕、要查「处理到哪一步了」 | **数据库唯一索引** | `UNIQUE KEY uk_event_id (event_id)`（`pickup_face_event`），插入冲突即视为重复 |
| 只是「别重复报警」，量大门禁、事件表已有唯一索引 | **Redis TTL** | key = `tiji:ai:event:{eventId}`（前缀按项目定），TTL 取 `ai-event-dedup-seconds`，默认 600s，缺省/≤0 回退 600 |

**Redis 方案必须 fail-open**：Redis 挂了是更大故障，此时把事件挡在门外等于**静默丢报警**。
宁可重复报警也不能丢。写标记失败只影响去重效果，不影响已成功的转发。

**幂等标记必须在副作用成功之后才写**。顺序反了（先写标记再转发）会导致：
转发失败 → 标记已存在 → 对方重投被幂等挡住 → **该事件永久丢失**。

> 为什么幂等责任落在接入侧：下游（消息中心）对报警通常**不做重复抑制**，对方重投就会重复报警。
> 一条推送可能带多条事件 → 幂等判定与响应统计都要按**单条事件**来，不是按整条推送。

### 5.5 无登录态回调的身份注入

回调没有登录态，但下游 Feign / RPC 调用会查租户表 → 抛「请求未授权」。要显式注入服务身份：

```
① 本服务内：把只带 tenantId/orgCode 的最小用户对象写入请求属性（让租户插件能取到租户）
② 向下游：写服务身份请求头（形如 Job-Auth = encrypt(tenantId:orgCode)），
   由 Feign 拦截器自动带给下游
```

漏了 ② 的症状：回调本地下游报「请求未授权」，白名单放行了请求却被下游拒。

### 5.6 报文建模：必须抓真报文

**不要照官方文档示例写 DTO**。海康推送是三层嵌套（`method` → `params.events[]` → `event.data`），
DTO 建模细节、真实样例与字段拼法见 `references/payloads.md`。

**建模四层**（与业务解耦的关键）：

| 层 | 类 | 职责 |
|----|----|------|
| 协议模型 | `XxxCallbackDTO` | 按真实报文结构建模 + 平铺形态兜底；未知字段进 `extra` |
| 扁平模型 | `XxxEventRecord` | 一条事件的归一字段，与报文结构解耦 |
| 展平器 | `XxxFlattener` | 嵌套 → `List<XxxEventRecord>`，取值规则集中一处 |
| 业务转换 | `XxxConverter` | `XxxEventRecord` → 业务命令对象 |

配套要求：

- 未知字段用 `@JsonAnySetter` 收进 `extra` 并打日志 —— 现场拿到真报文后按日志补 `@JsonAlias`，
  **别名不得与其它字段的主名重名**（Jackson 会判属性冲突）。
- 字段名逐个核；平台类数组（AI 事件的 `data.regionEntrance[]`）**数组名就是算法名**，随版本变化
  无法穷举 → 统一 `@JsonAnySetter` 收集，再由专门的提取器取值。
- `targetAttrs` 的 key 大小写在不同版本不一致，取值一律**忽略大小写**。
- **单测用真报文原文**，别用自己编的扁平 JSON。

### 5.7 人员标识的双键匹配

```
data.ExtEventPersonNo（为 "0" 视为没有）
  → data.ExtEventIdentityCardInfo.IdNum（海康原文末尾常带空格，需 trim）
```

匹配顺序：先按业务侧保存的 `hik_person_id` 查，查不到再按 `id_card` 查。

### 5.8 图片处理：当场转存

海康报文里的图片引用是会过期的临时地址（带 digest），或本身不可访问的相对地址。
必须在**回调线程内同步**完成归档（换直链 → 下载 → 转存附件 → 回填平台地址）。
细节见 `references/payloads.md` §7。

---

## 6. 框架三：事件订阅

### 6.1 契约

```java
public interface SubscriptionTargetProvider {
    /** 本域标识，用于日志前缀（face-event / ai-event） */
    String label();
    /** 构造订阅参数。★ 配置不全也要正常返回（字段空即可），不要抛异常 */
    HikSubscriptionTarget target();
    /** 是否允许本服务自动注册。★ 默认关闭 */
    boolean enabled();
}
```

新增订阅目标 = 加一个实现类，注册器自动收集。三条硬约束：

1. **`target()` 不许抛异常**。配置不全返回空字段即可，由订阅服务统一判「跳过」。
   Provider 抛异常会把整个注册流程带崩。
2. **`enabled()` 默认关闭**。注册会改变**海康侧**的订阅关系 ——
   没拿到现场事件码、没和对方确认前，不应自动做这件事。
3. **`callbackPath` 必须等于 `eventDest` 的 path 段**。海康签名用的 Url 段 = 订阅里登记的
   `eventDest` 的 path，两者不一致 → 回调全量验签失败（或全量进不来）。

### 6.2 注册策略（四条硬规则）

| 规则 | 理由 |
|------|------|
| **先查后写** | 海康侧已按我方地址订阅了目标码 → 什么都不做；缺订阅 → 补订阅 |
| **不自动退订** | 海康退订接口只认 `eventTypes`（不认 `eventDest`），退订会波及同一 appKey 下订阅同样事件码的**其它系统**。目标码已被订到别的地址时，只告警交人工 |
| **冲突不阻断整批** | 撞上冲突码时把冲突码剔出待订集合，同批其余码照常补订阅 |
| **失败不阻断启动** | 海康不可达 / 证书问题 / 网关未放行都不该让业务进程起不来。注册异常只记 ERROR |

注册结果的六种状态：`SKIPPED` / `ALREADY_OK` / `SUBSCRIBED` / `CONFLICT` /
`PARTIAL_CONFLICT` / `FAILED`。

> 补订阅**成功后要复核一次**「是否已订上」：多实例并发注册时，另一个实例可能已经订上了。

### 6.3 巡检补偿 Job

每 10 分钟跑一次：读配置里的事件码列表 → 查海康当前订阅 → 补订缺的码。

**这个设计让「新增一种事件类型」变成纯配置操作**：

```
改配置中心的事件码列表 → 热更新 ≤30s → 巡检 ≤10min 自动补订 → 不用改代码、不用发版
```

### 6.4 事件码必须现场实测

按推荐顺序：

1. ⭐ **抓真实推送**：`scripts/hik-capture-sink.py` 起接收器，把海康的 `eventDest` 临时指过来，
   报文里的 `eventType` 就是真码；
2. **门禁事件查询接口**（只对门禁类有效）：`POST /artemis/api/acs/v2/door/events`；
3. iSC「门禁管理组件 → 事件订阅配置」界面（列出所有可选事件类型及码值）；
4. 已有订阅的 `eventSubscriptionView` 返回；
5. 让对方给事件码表（PDF 附录或配置界面截图）。

⚠️ 门禁事件查询接口查不到 AI 分析事件（AI 事件属视频/智能分析域），
拿门禁接口反查 AI 事件码会得出错误结论。

### 6.5 订阅的四种登记方式

| 方式 | 做法 | 适用 |
|------|------|------|
| 手工 | iSC「事件订阅配置」界面填 `eventDest` + 勾选事件类型 | 首次联调、临时验证 |
| 接口 | `POST /artemis/api/eventService/v1/eventSubscriptionByEventTypes` | 可脚本化、可重复执行 |
| 服务启动自动注册 | 打开 `*.subscribe-enabled` 开关 | **生产推荐** |
| 巡检自动补订 | 定时 Job | 长期兜底 |

---

## 7. 框架四：数据同步（跨系统一致性）

### 7.1 为什么需要任务框架

海康侧不可控：会超时、会限流、接口是异步受理（权限下发给 taskId，配置单异步入库）。
把「调海康」直接放在用户请求里，会出现「用户点了保存但海康没收到」且无法补偿。

解法：**业务侧只落意图（同步任务），后台异步执行 + 补偿**。

### 7.2 任务表

```sql
CREATE TABLE `<prefix>_hik_sync_task` (
  task_id                varchar(64)  NOT NULL COMMENT '任务唯一 ID（UUID 无横线）',
  person_type            varchar(16)  NOT NULL COMMENT '人员类型',
  person_id              bigint       NOT NULL COMMENT '业务主键',
  operation              varchar(16)  NOT NULL COMMENT 'ADD/UPDATE/ENABLE/DISABLE/DELETE',
  hik_person_id_snapshot varchar(64)  NULL COMMENT '删除/停用前 personId 快照',
  status                 varchar(16)  NOT NULL COMMENT 'PENDING/RUNNING/RETRY/SUCCESS/FAILED',
  retry_count            int          NOT NULL DEFAULT 0,
  next_retry_at          datetime     NULL COMMENT '下次重试时间',
  error_code             varchar(64)  NULL COMMENT '海康原始 hex 码',
  error_message          varchar(500) NULL COMMENT '海康原始 msg',
  lease_token            varchar(64)  NULL COMMENT '租约令牌（ack 时校验，防并发）',
  lease_expires_at       datetime     NULL COMMENT '租约到期（领取后 300s）',
  -- + 租户/审计字段（平台自动填充）
  PRIMARY KEY (task_id),
  UNIQUE KEY uk_task_id (task_id),
  KEY idx_status_next_retry (status, next_retry_at),
  KEY idx_lease_expires (lease_expires_at),
  KEY idx_person (person_type, person_id),
  KEY idx_status_update_time (status, update_time)   -- 告警扫描用
);
```

两个设计点：

- **`hik_person_id_snapshot` 必须有**。删除/停用时本地实体可能已逻辑删除，
  拿不到 personId 就没法回收海康侧的权限和人脸 → 残留「人已删却仍能刷脸开门」。
- **`idx_status_update_time` 专门给告警扫描**。FAILED 按 7 天保留，故障爆发期可达数千行。

**任务表是唯一真实来源**。它替代了内存 `ConcurrentHashMap` 方案，海康关闭再开启时任务能从库里恢复。

### 7.3 状态机

| 状态 | 含义 | 是否重试 |
|------|------|---------|
| `PENDING` | 待领取 | — |
| `RUNNING` | 执行中（**租约 300s**） | — |
| `SUCCESS` | 成功 | — |
| `RETRY` | 可重试失败，**退避 1s / 3s / 9s** | ✅ |
| `FAILED` | 永久失败（4xx、业务错误，或重试耗尽） | ❌ |

- **租约**：`RUNNING` 带到期时间。执行器崩溃后，租约过期的任务会被重新领取。
- **退避**：不要固定间隔重试，会在海康服务抖动时形成惊群。

### 7.4 领取与执行（租约模型）

```sql
-- 查询待领取
WHERE (status IN ('PENDING','RETRY') AND next_retry_at <= NOW())
   OR (status = 'RUNNING' AND lease_expires_at <= NOW())
ORDER BY next_retry_at ASC LIMIT 50

-- 领取（CAS，返回 0 表示已被其他实例抢走）
UPDATE ... SET status='RUNNING', lease_token=?, lease_expires_at=NOW()+INTERVAL 300 SECOND
WHERE ... AND (status IN ('PENDING','RETRY') OR lease_expires_at < NOW())

-- 回写结果（校验租约，防误写别人的任务）
UPDATE ... SET status=?, error_code=?, error_message=?, next_retry_at=?, lease_token=NULL
WHERE task_id=? AND lease_token=?
```

四个必须遵守的实现纪律：

| 纪律 | 理由 |
|------|------|
| **领取不带事务** | 避免长事务；执行在独立事务里 |
| **`@Transactional` 方法必须放在独立 Bean** | **自调用不走 Spring 代理**，`@Transactional` 被旁路 → claim 与 ack 不在同一事务 → 任务卡在 RUNNING |
| **回写必须校验 `lease_token`** | 否则慢实例会覆盖新实例的执行结果 |
| **Job 的 `scheduling` 保持默认（逐租户）** | 改成「非租户」会用裸线程查租户表，抛「请求未授权」 |

租约时长 300s：够一次外呼（含重试 1+3+9 秒）跑完，又不至于太长导致崩溃后卡太久。

### 7.5 重试与失败落库

| 执行结果 | 处理 |
|---------|------|
| 成功 | 回写 `SUCCESS`，清错误与租约 |
| 可重试失败 且 递增后 `retry_count < 3` | `next_retry_at = now + 退避(1s/3s/9s)`（按本次 `retryCount` 取 `min(n,2)`），回写 `RETRY` + `incrementRetryCount` |
| 可重试失败 且 递增后 `retry_count >= 3` | 回写 `FAILED`，错误信息用 `appendWithinColumn(..., "（超过最大重试次数）", 500)` 追加 |
| 永久失败（4xx / 业务错误） | 回写 `FAILED`，默认原因「永久失败（4xx或业务错误）」 |
| 跳过（`enabled=false`） | **退回 `PENDING`**、`next_retry_at=now`、清错误与租约，不算失败 |

`error_code` 截断到 64 字节、`error_message` 截断到 500 字节（在 executor 统一处理；
`HikSyncService.truncateError` 同步层也做 500 截断）。可重试判定（`isRetryableError`）：
遍历异常 cause 链，`ServiceException` 用 `HikSyncResultCode.fromMessage(msg)` 反查到枚举则取其
`retryable`，**反查不到返回 false**；`IOException` 返回 true；其余 false。

三个必须避开的实现坑：

1. **拼后缀前先给后缀预留列宽**。历史实现「先截到 500 再拼后缀」→ 最长 510 →
   MySQL 严格模式 `data too long` → **整个事务（含 claim）回滚** → 任务永远停在 RETRY，
   每 30s 重复外呼，永远进不了 FAILED，告警也扫不到。正确做法：先给后缀留出长度再截正文。
2. **可重试判定不能用 `msg.contains("5")`** 这种模糊匹配（会把「5 条记录」「端口 8501」判成可重试）。
   正确做法：走错误码枚举的 `retryable` 标记 + 异常类型（`IOException` 默认可重试）。
3. **错误信息要落海康原始码**。`error_code` 存海康 hex 码、`error_message` 存可读原因，
   且两者都要**真的写进去**（RETRY 分支也要写，不能清空）。

### 7.6 补偿与告警 Job

| Job（`@XxlJob` handlerId） | 频率 | 作用 |
|----|------|------|
| `hikSyncTaskRecoveryScan` | 30s | 领取 PENDING / 租约过期的 RUNNING / 到期的 RETRY 任务（每批 `LIMIT 50`；`enabled!=true` 直接跳过查询） |
| `hikSyncAlarmScan` | 1h（`0 0 * * * ?`） | 扫学生 `hikRetryCount > 3 && hikSyncStatus=SYNC_FAILED`、家长 `>3 && status=2`，以及 `pickup_hik_sync_task.status='FAILED'` 且 `update_time >= DATE_SUB(NOW(), INTERVAL 2 HOUR)`；明细 LIMIT 100、总数单独 count；**只打 XXL-Job 告警日志，不发钉钉** |
| `faceEventCompensationScan` | 5min（`0 0/5 * * * ?`） | 补偿「事件已收但下游动作未完成」的记录 |
| `entryLogSyncScan` | 30s | 拉取门禁事件对账（游标表 `pickup_sync_cursor`，首启初始化 now-1h，取窗时回退 5 分钟重叠） |
| `aiEventSubscriptionScan` | 10min（`0 0/10 * * * ?`） | 事件订阅巡检补偿（handlerId 沿用旧名，勿改） |

告警扫描的三个要点：

1. **时间谓词用数据库时钟**：`update_time >= DATE_SUB(NOW(), INTERVAL 2 HOUR)`。
   `update_time` 是数据库 `NOW()` 写的，用 JVM 时区比对会整体偏移。
2. **回看窗口必须大于调度间隔**，否则恰好落在两次扫描之间的失败会漏掉。
3. **明细 LIMIT 100，但总数单独 count 一次**，否则汇总行会低报故障规模。

FAILED 是终态、不再被领取，所以靠时间窗口限定，否则每小时重报历史失败。

### 7.7 personId 派生（含「代数」）

```
personId = 确定性UUID( 业务主键 + 人员类型 + 代数 )   → 32 位十六进制
```

**必须是确定性 UUID**（UUID v3 / MD5），不能用随机 UUID：
重试必须算出**同一个** personId，否则海康侧会留下一批本地再也查不到、也删不掉的孤儿人员。

实现口径（与服务端、`scripts/hik-person-id.sh` 同算法，并用测试钉死期望值）：

```
输入串 = "<系统前缀>:hik-person:<类型>:<主键>[:g<代数>]"
输出   = MD5 → 改写 UUID 版本位(v3)与 variant 位 → 去横线取 32 位 hex
```

参考实现（`HikPersonIdGenerator`）：前缀 `tiji-pickup:hik-person:`，类型取值 `student` / `parent`；
**代数 0 或负数/为空时不追加后缀**，代数 > 0 才追加 `":g"+generation`。
`scripts/hik-person-id.sh` 默认前缀 `app`，对齐本项目须设 `HIK_PERSON_ID_NAMESPACE=tiji-pickup`。

**代数**：

- 代数 0 = 初始派生；
- 当确认旧 ID 已被海康**回收站占用**（按 ID 查不到人、但新建报「已存在」）时 **代数 +1**，
  给同一业务人员换一个全新的海康标识；
- **代数必须随人员记录持久化**。任务重试若退回代数 0，会再次撞上同一个被占用的 ID；
- **同一代数必须永远派生同一个 personId**；
- 代数 0 的派生结果与历史数据一致，升级不需要回填。

**「已存在」必须回查区分两种语义**：

| 回查结果 | 含义 | 处理 |
|---------|------|------|
| 人员**可见** | 海康上确实有这个人（之前建过） | 收敛为「已同步」，**不换代** |
| 人员**不可见**（查不到） | 该 ID 被软删除进了回收站，占用且不可用 | **代数 +1**，同一任务内用新 ID 重建 |

⚠️ **海康删除人员是软删除（进回收站），personId 永久不释放** ——
删掉 `"1"` 后再用 `"1"` 建人仍返回「人员已存在」。这是「代数」机制存在的根本原因。

⚠️ 单次任务最多尝试 3 个代数（原始代 + 最多 2 次换代），耗尽后交给任务重试机制，
**不新增错误码**。换代时写 WARN（含旧/新 personId、代数、原因），
**不向调用方报错、不写业务错误列** —— 换代是内部恢复，不是失败。

### 7.8 「人脸授权」的口径

**人脸授权** = 把人员的人脸照片下发到海康 + 为其在目标门禁设备上配置长期通行权限，
**两者都成立，闸机才会认人并开门**。只有人脸没有权限 → 闸机回报认证成功却不开门。

关键规则：**授权判定的入口是人脸结果，不是人员同步结果**。

```
人员同步成功 + 人脸下发失败 → 不授权（人脸没上去时下发的权限是一张永远用不上、
                                   还会让现场误判「已授权」的空白凭据）
```

**权限失败不改变人员同步结果**，只把原因并入同步错误信息（`hik_sync_error`，500 字符截断，
`appendReason` 相同原因不重复追加）—— 人员已经建好了，不能因为权限没下发就把它标成「同步失败」让人重传照片。

参考实现里的授权触发口径（与代码一致）：

| 场景 | 是否下发/回收权限 |
|------|------------------|
| 学生 ADD | 建人/收敛成功且 `status==1` 时下发 `enter-resources` 长期权限 |
| 学生 ENABLE | 无 `hikPersonId` 则先走 ADD；`status==1` 时下发进门权限 |
| 学生 UPDATE | `singleUpdate` + `syncFace`，**不重新下发权限** |
| 学生 DISABLE / DELETE | 回收 `enter-resources` + `exit-resources`（DELETE 随后 `batchDelete`） |
| 家长 ADD/UPDATE | `parent-face-grant-enabled=true` 且 `status==1`、`hikPersonId` 非空、`faceId` 非空且 `hikFaceStatus==1`、`parentEnterResources` 非空才下发家长进门权限；失败吞异常并把 `家长进门权限下发失败：...` 合入 `hik_sync_error` |
| 家长 ENABLE | 本地无 faceId 时先回查；回查到则回填并 `status=1` 再走授权，查不到/回查失败写明确原因且不下发 |
| 家长 DISABLE | 回收家长进门权限 + 回收**关联学生的短时出门权限**（按 `relMapper.findStudentHikPersonIdsByParentId`） |
| 家长 DELETE | 先回收关联学生出门权限 → 回收家长进门权限 → `batchDelete` |

学生停用/删除时若实体查不到（已逻辑删除），用任务上的 `hikPersonIdSnapshot` 继续回收；
`shouldRevoke = 实体为空 || status != 1`（任务乱序保护：排队期间被重新启用则跳过回收）。

### 7.9 停用 / 启用 / 删除 = 权限操作

远端没有「停用」这个概念，只有「权限」和「人员」：

| 业务动作 | 远端动作（学生） | 远端动作（家长） |
|---------|-----------------|-----------------|
| 启用 | 无 `hikPersonId` 先建人；否则重新下发进门权限 | 无 `hikPersonId` 先建人；否则必要时回查 faceId 后下发家长进门权限 |
| 停用 | 回收进门 + 出门权限，**人员本身保留** | 回收家长进门权限 + 关联学生出门权限，人员保留 |
| 删除 | 回收进门 + 出门权限 → `person/batch/delete`（不单独调 face/delete） | 回收关联学生出门 → 回收家长进门 → `person/batch/delete` |

停用不删人，是为了不丢失历史事件关联与人脸数据。

**任务乱序保护**：任务在队列里排着的时候，人员状态可能已经变了。
执行时**一律以当时的最新本地状态为准**，不要用入队时的快照。

### 7.10 「同步首次 + 异步兜底」

海康要求回调 **5 秒内返回 200**（见 `README` / `ops.md` §1 的两条硬约束），
所以回调里不能做慢操作。口径：

```
回调线程：落库（authorized=0） → 同步下发一次权限 → 成功则置 authorized=1
          （同一人员短时间内已成功授权过 → 判重复，跳过重复下发）
补偿 Job：每 5 分钟扫两类记录
  ├─ authorized=0 待授权：
  │    ├─ 仍在有效窗口 + 一个扫描周期宽限内 → 重试下发 → 置 1
  │    └─ 已超窗口 + 宽限                   → 置 2（已过期，转人工核查）
  └─ authorized=1 已授权且已过窗口：
       └─ 回收关联人员的短时出门权限（仍有有效授权的跳过）→ 置 3（已过期已回收）
```

- **补偿任务判过期的窗口，必须与下发时长同源**（同一个配置项），否则会出现
  「补偿判定已过期、但权限其实还在有效期内」的不一致。
- **宽限**（一个扫描周期）保证卡在扫描边界失败的待授权事件至少能被补发一次。
- **过期回收是必须的**：短时权限到期后若只在库里标记状态、不调海康回收，过期权限会长期留在
  设备上 → 刷脸提示「权限过期」，人脸库随刷脸事件不断膨胀、闸机识别变慢。

---

## 8. 人脸与图片处理

### 8.1 源图片的两种形态（必须先分流）

业务表里存的照片引用可能是：

| 形态 | 例子 | 处理 |
|------|------|------|
| **附件 id** | `2112979049366622209`（纯数字） | 调附件服务取字节 |
| **HTTP 直链** | `http://oss/.../face.jpg` | 直接下载 |

⚠️ 历史坑：旧实现把两种形态都丢给 `URI.create(...)`，附件 id 每次以
「URI with undefined scheme」降级 → **人员永远不带 faces 建人**，人脸从未下发成功过。

正确做法：先判形态再分流，**任何一步失败一律返回 null 降级**，
由上层决定「不带 faces 建人」，绝不抛异常打断人员同步主路径。

### 8.2 落库边界要 fail-closed

业务侧存照片引用时做校验：

- 只接受**纯数字附件 id**（正则 `^\d{1,19}$`），**显式拒绝 `http(s)://` 外链**；
- 必须是 JPG，且体积落在 `face-min-bytes` ~ `face-max-bytes` 区间；
- 附件服务不可用时**拒绝**（fail-closed），不要放行。

理由：放行一个无效引用，错误会推迟到「同步海康」才暴露，
现场看到的是「照片明明传了，为什么人脸没上去」，比当场报错难查得多。

### 8.3 压缩策略

上传与导入两条入口共用同一个压缩器，把原图压进海康要求的区间：

```
原图上限 5MB、最小 200×200、长边 ≤10000、总像素 ≤40MP
长边 2048 起按 0.8 递减 + 质量二分（最多 8 次）
目标体积落在 [faceMinBytes, faceMaxBytes]，ceiling 取 faceMaxBytes
```

超限照片在页面上直接拒绝保存、在导入结果里作为**行级错误**返回。
海康规格：**只接受 JPG（magic bytes `FF D8 FF`），10KB–200KB**。

### 8.4 上传海康的两条路径

| 路径 | 场景 | 注意 |
|------|------|------|
| **建人时随 `faces` 一起提交**（`POST /artemis/api/resource/v1/person/single/add`） | 首选 | ⚠️ 必须用带 `faces` 的接口：`person/batch/add` **没有 `faces` 字段**，照片被**静默丢弃** → 人建出来了但刷脸过不了闸机 |
| **独立人脸接口**（`face/single/add|update|delete`） | 后续换照片 / 补传 | 先按 personId 回查 faceId（三态：有脸 / 查询成功但无脸 / 查询失败）：有则 update，无则 add |

人脸源图片加载（`HikFaceImageProvider` / `HikFaceImageLoader`）：先 trim；`http(s)://` 直链走
`HikFaceImageLoader`（连接超时 5s、请求超时 10s、跟随重定向，校验字节区间与 `FF D8 FF`）；
否则必须是纯数字附件 id（`PhotoAttachmentGuard.isAttachId`），经
`IAttachClient.fileAttachBase64ById(tenantId, orgCode, id)` 取字节；任一步失败返回 null + WARN，
不抛异常；租户/机构取不到也降级返回 null。

独立人脸接口的回查要**返回三态**（有脸 / 查询成功但无脸 / 查询失败），
不能把后两者都折成 null —— 「查询失败」和「没有脸」的处置完全不同。

⚠️ `add` 接口的返回里可能**没有 faceId**（网络超时、5xx 属瞬时失败）。
这时要**再回查一次**才能拿到 faceId，漏掉这次回查就再也拿不到了。

### 8.5 一人一张脸

海康允许同一人员登记多张人脸，且**每张都能独立完成 1:N 比对并开门**。
所以「多留一张」不是冗余备份，而是**留了一把仍然能开门的旧钥匙**。

**每一条写入人脸成功的路径都要收敛到同一个清理入口**：

```
写入成功 → 回查该人员的全部 faceId → 删除除本次之外的
```

收敛点包括：新增带脸、平台回传 faceId、回查发现已有人脸、覆盖更新、补传新增。
只在「回查发现已有人脸」的分支里顺带删除是不够的。

**提取 faceId 时必须严格按 personId 匹配**：缺 personId 的行无法确认归属，
放行会把别人的 faceId 回填到自己身上。

### 8.6 抓拍图固化

海康给的图片引用两种形态：完整 http 地址（带 digest 过期）或相对地址（不可访问）。
必须在**回调线程内同步**完成：换直链 → 下载 → 校验 magic bytes → 转存附件服务 → 回填平台地址。
详细字段位置与流程见 `references/payloads.md` §7。

---

## 9. 配置项组织

全部收敛在一个 `@ConfigurationProperties(prefix = "hikvision")` 下，便于热更新与整体开关：

```yaml
hikvision:
  enabled: false                 # ★ 默认关闭；总开关
  base-url: https://isc.example.com
  app-key: ...
  app-secret: ...

  connect-timeout-ms: 5000       # 写入 SDK 全局静态字段，构造器里生效
  read-timeout-ms: 10000
  max-retries: 3

  # 平台侧资源
  default-org-index-code: ...
  default-real-name-type: "111"  # 111=身份证，与海康「实名标识设置」一致

  # 人脸照片规格（海康：只接受 JPG，10KB–200KB）
  face-min-bytes: 10240
  face-max-bytes: 204800

  # 权限下发目标设备（用 acsDevIndexCode，不是 doorIndexCode）
  enter-resources:
    - resource-index-code: "..."
      channel-nos: [1]
  parent-enter-resources: [...]
  parent-face-grant-enabled: true   # 家长人脸下发成功后是否自动下发长期进门权限（默认 true）
  exit-resources: [...]
  exit-grant-seconds: 300

  # 回调（当前实现验签已下线，callback-path 仍被订阅注册器拿来做 path 一致性自检）
  # 注意：刷脸回调的 path 字段名是 callback-path（不是 face-event-callback-path）
  callback-path: /api/pickup/callbacks/face-event
  face-event-callback-url: https://<biz-domain>/api/pickup/callbacks/face-event
  face-event-event-types: [196893]   # 默认 null（不订）
  face-event-subscribe-enabled: false
  face-event-tenant-id: ...
  face-event-org-code: ...
  ai-event-callback-path: /api/hikvision/callbacks/ai-event
  ai-event-callback-url: https://<biz-domain>/api/hikvision/callbacks/ai-event
  ai-event-event-types: [131585, 131586, 131588, 131590, 131593, 131605, 131664, 192514, 192515, 192517]
  ai-event-subscribe-enabled: false
  ai-event-tenant-id: ...
  ai-event-org-code: ...
  ai-event-dedup-seconds: 600
  ai-event-subscribe-sub-type: 0
  ai-event-subscribe-event-lvl: [1, 2, 3]

  # 抓拍图转存
  ai-picture-archive: true
  ai-picture-max-bytes: 5242880
  ai-picture-timeout-ms: 3000
```

⚠️ **属性名以 `HikvisionProperties` 代码为准**（上面全部是当前字段）：
`callbackPath` = `callback-path`、`parentFaceGrantEnabled` = `parent-face-grant-enabled`、
`aiEventCallbackUrl` / `faceEventCallbackUrl` 必填才能自动订阅；
`enabled=true` 时启动校验仅要求 `base-url` / `app-key` / `app-secret` 非空且
`exit-grant-seconds > 0`，不满足抛 `IllegalStateException` 阻止启动；
`enabled=false` 时即使 `base-url` 不合法也不报错，真正外呼由 `requireConfig` 抛 `HIK_SYNC_FAILED`。

配置纪律：

- 全部走 **加密配置命名空间**（`appSecret` 不能明文）；
- `@ConfigurationProperties` 热更新最长 30s，**改配置不用重启**（超时除外，见 `protocol.md` §2.4）；
- 平台实例/版本相关的值（事件码、orgIndexCode、设备 indexCode）一律进配置，不进代码；
- 启动时校验必填项：`enabled=true` 而缺 base-url/appKey/app-secret → **启动直接失败**，
  不要留到运行时才炸。

---

## 10. 迁移到新项目的落地清单

按顺序做，每步都有验收标准。带 ☐ 的项是**不可跳过**的。

### 阶段 0：准备（0.5 天）

- ☐ 向对方索取：iSC 地址、appKey/appSecret、**接口权限白名单**、**调用方出口 IP 白名单**、
  实测事件码表、iSC 版本号
- ☐ 确认 SDK 依赖可得。官方 `com.hikvision.ga:artemis-http-client` 公网仓库**没有**，
  需镜像到内网 Nexus
- ☐ 确认现场网关路径前缀（`/artemis` 有无）、自签证书策略、出口 IP
- ☐ 建 `hikvision.*` 配置类，**`enabled` 默认 false**，启动时校验必填项

### 阶段 1：协议层（1 天）

- ☐ 引入官方 SDK，封装通用出站客户端（拿到完整 HTTP 状态码，别用 String 重载）
- ☐ 超时写进 SDK 全局静态字段（在 Bean 构造器里写，构造早于任何 HTTP 调用）
- ☐ 错误码映射表：海康 hex 码 → 我方业务码，异常 message 必须同时带**海康原始 code 与 msg**
- ☐ 判定「可重试 / 不可重试」：HTTP 4xx 立即失败不重试；HTTP 5xx 与网络异常在 HTTP 层重试；
  业务失败（HTTP 200 + `code != "0"`）由业务层判断，任务层按错误码枚举 `retryable` 标记决定是否重试
- ☐ ⚠️ 记住**业务失败是 HTTP 200 + `body.code != "0"`**，不是 HTTP 4xx
- ☐ 验签组件（若现场推送带签名头才启用）：**原始字节快照**验签，不许用反序列化后的对象

### 阶段 2：入站回调（1 天）

- ☐ 建 `openapi` 包：`callback`（验签基建）、`event`（订阅基建）、各接入域（`door`/`ai`…）
- ☐ 回调控制器**自己控制 HTTP 状态码**
- ☐ 显式绑定租户与机构（回调无登录态），并向下游注入服务身份
- ☐ 幂等：以对方的事件 ID 为键，Redis TTL 覆盖对方的重投窗口；
  **幂等标记在副作用成功之后才写**
- ☐ 抓一条**真实报文**再建模，不要照文档示例写 DTO

### 阶段 3：事件订阅（0.5 天）

- ☐ `SubscriptionTargetProvider` 契约 + 启动注册器 + 巡检补偿 Job
- ☐ 注册策略：先查后写、**不自动退订**、冲突码剔出本批但不阻断整批、失败不阻断启动
- ☐ 事件码列表做成**配置项**（新增事件类型只改配置，不发版）

### 阶段 4：数据同步（1–2 天）

- ☐ 同步任务表（见 §7.2）+ 状态机 + 租约 + 退避重试
- ☐ **两层重试分开**：HTTP 层与任务层上限独立
- ☐ `@Transactional` 的执行方法放**独立 Bean**，别自调用
- ☐ personId 确定性派生（业务主键 + 类型 + 代数），代数随人员记录持久化
- ☐ 「人脸授权」的判定入口是**人脸结果**，不是人员同步结果
- ☐ 一人一张脸：所有写入成功路径收敛到**同一个清理入口**
- ☐ 补偿 Job（扫描 PENDING/RETRY 任务）+ 告警 Job

### 阶段 5：联调（1–2 天）

- ☐ 准备直连排障、回调抓包、订阅管理脚本/工具
- ☐ 按 `ops.md` 的 **L1→L2→L3→L4** 分层定位，不要一上来翻业务日志
- ☐ 事件码实测：抓真实推送读 `eventType`

### 阶段 6：上线（0.5 天）

- ☐ 配置清单核对（`ops.md` §5）
- ☐ 网关放行回调路径 + **按对方出口 IP 白名单**（若已下线验签）
- ☐ 定时任务注册所有巡检/补偿 Job
- ☐ 应急开关验证：`hikvision.enabled=false` 能 30s 内停掉全链路外呼
- ☐ 回滚预案：任务表清空、游标重置
