# 海康 Artemis 协议与签名规范

> 供实现与排障使用。协议原文口径以海康开放平台文档为准，本文只记录**实战确认过的形态**
> 与**必须避开的坑**。

---

## 1. 网关路径

```
POST https://<isc-host>/artemis/api/<模块>/v<n>/<资源>/<动作>
```

⚠️ `/artemis` 前缀**不同现场可能不一致**。写死前用
`scripts/hik-api.sh call POST <path> '<body>'` 逐个路径试，或确认后固化到配置项。

本项目使用过的路径（**均需现场实测**，不要直接照抄）：

| 用途 | 路径 |
|------|------|
| 门禁事件查询 | `POST /artemis/api/acs/v2/door/events`（代码封装于 `HikvisionDoorEventClient`） |
| 门禁设备列表 | `POST /artemis/api/resource/v2/acsDev/search` |
| 摄像头列表 | `POST /artemis/api/resource/v2/camera/search` |
| 人员列表 | `POST /artemis/api/resource/v2/person/advance/personList`（`personIds` 逗号分隔字符串，pageNo=1/pageSize=10） |
| 人员新增（**带 `faces`**） | `POST /artemis/api/resource/v1/person/single/add` |
| 人员更新 | `POST /artemis/api/resource/v1/person/single/update` |
| 人员删除 | `POST /artemis/api/resource/v1/person/batch/delete` |
| 人脸新增 / 更新 | `POST /artemis/api/resource/v1/face/single/add` / `update` |
| 人脸删除 | `POST /artemis/api/resource/v1/face/single/delete` |
| 权限新增 / 删除 | `POST /artemis/api/acps/v1/auth_config/add` / `delete`（删除也是 POST，不是 HTTP DELETE） |
| 权限查询 | `POST /artemis/api/acps/v1/auth_config/search`（当前代码未封装，运维实测用） |
| 权限配置单进度 | `POST /artemis/api/acps/v1/auth_config/rate/search`（当前代码未封装，运维实测用） |
| 组织列表 | `POST /artemis/api/resource/v1/org/orgList` |
| 事件订阅 | `POST /artemis/api/eventService/v1/eventSubscriptionByEventTypes` |
| 订阅查询 | `POST /artemis/api/eventService/v1/eventSubscriptionView` |
| 事件退订 | `POST /artemis/api/eventService/v1/eventUnSubscriptionByEventTypes` |
| 获取事件图片直链 | `POST /artemis/api/video/v1/events/picture` |
| 网关 token | `POST /api/v1/oauth/token`（**注意没有 `/artemis` 前缀**） |

⚠️ **人员新增用 `person/single/add` 而不是 `person/batch/add`**：`batch/add` 的请求体没有
`faces` 字段，照片会被静默丢弃（人建出来了但刷脸过不了闸机）。代码里 `HikPersonClient` 全部走
`single/add`、`single/update`、`batch/delete`。

**分层信号**：`0x0240104b`（`api url error`）说明**签名链路已通**，只是路径不存在。
网关路由在验签之后。看到这个码就不用回头查 appKey / 证书了。

---

## 2. 出站签名

### 2.1 签名算法

```
StringToSign = HTTPMethod + "\n"
             + Accept          + "\n"     ← 请求带了该头才拼，缺失则整段省略
             + Content-MD5     + "\n"     ← 同上
             + Content-Type    + "\n"     ← 同上
             + Date            + "\n"     ← 同上
             + CanonicalHeaders                    ← 小写 key、字典序、每段末尾带 \n
             + Uri

Signature = Base64( HMAC-SHA256( appSecret, StringToSign ) )
```

**CanonicalHeaders** 只包含 `x-ca-signature-headers` 声明的那些头（通常
`x-ca-key,x-ca-nonce,x-ca-timestamp`），格式 `key:value\n`，按 key 字典序。

**Url 段** = `path[?sortedQuery]`。query 按 key 字典序拼接，用原始解码值
（不做 URL 编码转换），与官方 SDK 的实现保持一致。

**不参与签名的头**（白名单，官方 SDK 的 `SignUtil` 会无条件签所有 `x-ca-*` 头，
所以入站验签必须自己剔）：

```
accept / content-md5 / content-type / date / content-length /
server / connection / host / transfer-encoding /
x-application-context / content-encoding /
x-ca-signature / x-ca-signature-headers
```

### 2.2 必须随请求携带的头

| 头 | 必需 | 值 |
|----|------|-----|
| `x-ca-key` | ✅ | appKey |
| `x-ca-timestamp` | ✅ | **毫秒**时间戳（`System.currentTimeMillis()`），不是秒 |
| `x-ca-nonce` | ✅ | 随机串（hex 即可），**每次请求唯一** |
| `x-ca-signature` | ✅ | 上面的 Signature |
| `x-ca-signature-headers` | ✅ | 参与签名的头列表，逗号分隔 |
| `Content-MD5` | 有 body 时 | `Base64(MD5(body 原文))` |
| `Date` | 视实现 | RFC1123 GMT 格式（官方 SDK **不发** Date 头） |

### 2.3 五个最容易写错的地方

| 项 | 正确 | 常见错误 |
|----|------|---------|
| 签名编码 | `Base64` | 直接输出 hex |
| 时间戳 | **毫秒** | 用秒 → 网关判超时 |
| Content-MD5 | `Base64(MD5(body))` | 用了 SHA256，或只 hex 不 base64 |
| **空 body** | **不发 Content-MD5 头，StringToSign 里也没有这一段** | 照常算空串 MD5 → 网关重建的 StringToSign 少一段，必挂 `0x02401003` |
| 传输 body | `--data-binary` | 用 `-d`（会剥掉首尾换行，与签名时用的字节不一致） |

> 空 body 这条踩过一次：换取网关 token（`POST /api/v1/oauth/token` 无请求体）时，
> 网关回显的 StringToSign 里 `Content-MD5` 段**整段消失**。

### 2.4 官方 SDK 的四个实现细节（不看源码猜不到）

出向签名与 HTTP 调用、入向验签优先交给官方 SDK
`com.hikvision.ga:artemis-http-client:1.1.16.RELEASE`。四个坑：

**坑一：返回 String 的重载会丢掉 HTTP 状态码。**
`doPostStringArtemis` / `doGetArtemis` / `doDeleteArtemis` 内部走 `getResponseResult(response)`，
无论 2xx/4xx/5xx 都只 `return response.getBody()`，状态码在返回途中被丢弃。
→ **做法**：构造官方 `Request` + `Client.execute(request)`，拿到完整的
`statusCode` / `requestId` / `X-Ca-Error-Message` / body。
只有 `doGetResponse` / `doPostStringImgArtemis` / `doPostDownloadFileArtemis`
这三个返回 `Response` 的方法例外 —— 它们是给图片/文件下载用的，语义不对，别拿来发 JSON 接口。

**坑二：超时是全局静态，而且首次调用即缓存。**
`Request.timeout` 是**死参数**（唯一引用在一条被注释掉的代码行上）。真正生效的是
`Constants.DEFAULT_TIMEOUT`（连接超时，默认 5000）与 `Constants.SOCKET_TIMEOUT`（读超时，默认 60000），
而 `HttpUtil.wrapClient()` 缓存了静态 `CloseableHttpClient`，`HttpUtil.getConfig()` 缓存了
`RequestConfig` —— **第一次调用之后冻结**。
→ **做法**：在客户端 Bean 的**构造器**里把超时写进去（Bean 构造早于任何 HTTP 调用）。
副作用：这两个超时是**进程级全局**的，将来有第二个调用方会互相覆盖。
另外 Apache HttpClient 只有一个 socketTimeout，同时覆盖读和写，写超时配置无意义。

**坑三：`SignUtil` 把所有 `x-ca-*` 头都当成参与签名。**
`SignUtil.isHeaderToSign` 的判断是 `if (headerName.startsWith("x-ca-")) return true;`，
所以 `x-ca-signature` 和 `x-ca-signature-headers` 这两个头本身也会被算进 Headers 段。
出向没问题（SDK 是先算完签名再把这两个头加进去的），**入向验签必踩**。
→ **做法**：传给 SDK 前先剔除这两个头。另外两点：
- `SignUtil.buildStringToSign` 按 `Accept`/`Content-MD5`/`Content-Type`/`Date`
  **精确大小写**取值，Servlet 给的是原始大小写，必须先归一化；
- `SignUtil.buildHeaders` 会**写入**传入的 map（出向靠这个副作用把头发出去），
  所以只能传新建的 map，不能复用请求头快照。

**坑四：SDK 默认信任所有证书，且靠 host 前缀触发。**
`HttpUtil.wrapClient` 里 `host.startsWith("https://")` 才走 `sslClientNewV2()`
（`TrustStrategy.isTrusted` 恒 true + `NoopHostnameVerifier`）。
一旦有人改成传裸 host，SDK 会退回 `SSLContexts.createDefault()`，PKIX 才炸出来，
而排查方向会跑偏到「是不是该把海康证书导进 JVM truststore」—— 真正原因是**协议前缀丢了**。
→ **含义**：调试脚本默认带 `-k` 是脚本自研 curl 的选择，**不要把脚本的证书结论外推到服务侧**。

### 2.5 官方 SDK 不发 Date 头

换 SDK 后 `Date` 段问题不复存在：官方 SDK **不发 `Date` 头**，StringToSign 里对应段整体省略，
超时改由 `x-ca-timestamp` 判定。

> 历史坑：旧自研签名器的 `formatGmt` pattern 写死了 `'GMT'` 字面量但取 JVM 默认时区，
> 容器若是 CST 会发出「本地时间 + GMT 后缀」被海康判超时。该实现已随 SDK 替换删除。

### 2.6 签名对不上时的判据（最快的定位法）

海康在 `0x02401003` 的 `msg` 里会**原样回显它重建的 StringToSign**。

```bash
export HIK_SIGN_DEBUG=1
scripts/hik-api.sh call POST /artemis/api/resource/v1/org/orgList '{"pageNo":1,"pageSize":1}'
```

与海康回显的**逐行对比**：

- 一致 → 问题在 appKey/appSecret 配套、CRLF、尾部空格；
- 不一致 → 问题在头值来源（nonce/timestamp 生成两次、Accept 头多带、Content-MD5 多算一段）。

### 2.7 纯 shell 版签名（线上机器可直接粘）

```bash
METHOD="POST"
PATH_="/artemis/api/acs/v2/door/events"
BODY='{"pageNo":1,"pageSize":10}'

TS=$(date +%s)000                       # ⚠️ 毫秒，不是秒
NONCE=$(openssl rand -hex 8)
DATE_HDR=$(LC_ALL=C date -u +"%a, %d %b %Y %H:%M:%S GMT")
ACCEPT="application/json;charset=UTF-8"
CTYPE="application/json;charset=UTF-8"
CONTENT_MD5=$(printf '%s' "$BODY" | openssl dgst -md5 -binary | openssl base64)

# Headers 段：key 小写、字典序、每段末尾带换行
HDRS=$(printf 'x-ca-key:%s\nx-ca-nonce:%s\nx-ca-timestamp:%s\n' "$APP_KEY" "$NONCE" "$TS" | LC_ALL=C sort)

STS=$(printf '%s\n%s\n%s\n%s\n%s\n%s%s' \
      "$METHOD" "$ACCEPT" "$CONTENT_MD5" "$CTYPE" "$DATE_HDR" "$HDRS" "$PATH_")

SIG=$(printf '%s' "$STS" | openssl dgst -sha256 -hmac "$APP_SECRET" -binary | openssl base64)

curl -sS -w '\nHTTP=%{http_code}\n' -X POST \
  -H "Accept: $ACCEPT" -H "Content-Type: $CTYPE" -H "Content-MD5: $CONTENT_MD5" \
  -H "Date: $DATE_HDR" -H "x-ca-key: $APP_KEY" -H "x-ca-timestamp: $TS" \
  -H "x-ca-nonce: $NONCE" -H "x-ca-signature: $SIG" \
  -H "x-ca-signature-headers: x-ca-key,x-ca-nonce,x-ca-timestamp" \
  --data-binary "$BODY" "${HIK_BASE_URL}${PATH_}"
```

⚠️ `sort` 必须带 `LC_ALL=C`，否则不同 locale 下字典序可能不同 → 签名不一致。

⚠️ 签名里的动态值（nonce / timestamp / Date）必须**只生成一次**，签名与发送共用同一份。
踩过的坑：脚本生成 nonce A 放进请求头，签名函数内部又生成 nonce B 参与签名 → 每次必挂 `0x02401003`。

> 直接用 `scripts/hik-api.sh` 可以省掉手拼：`scripts/hik-api.sh call POST <path> '<body>'`。

---

## 3. 入站验签（仅当现场推送带签名头时启用）

> ⚠️ **当前代码状态（2026-11-03 起）：两个回调入口都已下线验签与 Content-MD5 校验** ——
> 线上实测 ISC 事件订阅推送不带任何 `x-ca-*` 头。控制器直接读原始字节 → 反序列化 → 业务处理，
> 安全边界改为**网关 / Nginx 按海康平台出口 IP 白名单** + `eventId` 幂等。
> 验签能力仍保留在 `HikvisionCallbackVerifier` / `HikvisionSigner`（若海康侧恢复签名推送可接回）。
> 下面记录验签实现要点，供新项目按现场事实决定是否启用。

### 3.1 必须用原始请求字节

`@RequestBody DTO` 会先经 Jackson 反序列化，**丢失原始字节**（字段顺序、空格、转义形式都可能变），
用它重算的签名必然与海康对不上。

正确顺序：

```
读原始字节 → 快照请求头 → 验签 → 之后才反序列化成 DTO
```

### 3.2 StringToSign 按实际收到的头动态构造

```
POST\n
[Accept \n]        ← 带了才拼，缺失则连换行一起省略
[Content-MD5 \n]
[Content-Type \n]
[Date \n]
SignedHeaders      ← 以 x-ca-signature-headers 声明为准
Url                ← 配置的回调 path；网关加前缀时先试配置值、再试实际 requestURI
```

**关键约束：发出去的头必须和参与签名的头严格一致。**
curl 默认会发 `Accept: */*`，不显式指定，服务端会把它算进签名段 → 必挂。

### 3.3 三类典型失败

| 现象 | 原因 |
|------|------|
| `signature invalid` | 时间戳单位（毫秒）/ 头集合 / `Accept: */*` / 签名是 Base64 不是 hex / path 不对 |
| `timestamp out of window` | 时间戳单位（秒 vs 毫秒） |
| `content-md5 mismatch` | 用 `-d` 而非 `--data-binary`，或中间代理改写了 body |

---

## 4. 网关 token（写接口额外要求）

部分平台上人员 / 人脸等**写接口**除签名外还要求 `access_token` 头：

```
code=<token错误码>  msg=Token is invalid.
```

⚠️ **不要只看 code**，不同接口/版本上这个码的含义会漂，排查时**先看 `msg` 再对码**。
实现上应判定「**msg 含 token 字样**」而不是匹配某个固定错误码。

```bash
scripts/hik-api.sh token            # POST /api/v1/oauth/token，有效期约 12h
scripts/hik-api.sh token --export   # 输出 export HIK_ACCESS_TOKEN=... 供其他命令使用
```

症状特征：**查得到人、删不掉人** —— 查询类接口不需要 token，写接口需要。

换取 token 时（代码实际行为，`HikvisionClient`）：

- **懒获取**：外呼默认不带 token，只有 2xx 响应解析后 `msg.toLowerCase().contains("token")`
  （按文案判定，不按固定码；现场码如 `0x09a01004`）才触发换发；
- 换发请求**不带旧 `access_token` 头**（直接 `executeOnce("POST", "/api/v1/oauth/token", null, null)`，
  空 body 不签 Content-MD5）；
- TTL 取响应的 `data.expires_in`，计算 `Math.max(ttl - 60, 60)` 秒；缺省兜底 600 秒；
- `refreshAccessToken()` 同步 + 双检，避免并发重复换；
- 换到 token 后**重发一次且不占用重试预算**（`attempt--`，一轮请求只换一次防死循环）。

### 4.1 HTTP 方法的注意事项

官方 SDK 的方法映射：`GET→GET`、`POST→POST_STRING`、`PUT→PUT_STRING`、`DELETE→DELETE`。

⚠️ **`Method.DELETE` 通道不携带请求体**（底层 `httpDelete` 没有 body 形参）。
需要 body 的删除语义走 POST（海康的权限删除接口本身就是 POST）。

---

## 5. 海康错误码对照表

### 5.1 网关层

| 海康 code | 含义 | 排查方向 |
|-----------|------|----------|
| `0x02401000/01` | APPKey 为空 / 合作方不存在 | 核对凭据 |
| `0x02401002` | 参数校验失败（代码里常与 `0x02401003` 一并映射为签名错误） | 先按签名链路查，确认签名无误再查字段/必填项 |
| `0x02401003` | **签名校验失败** | 见 §2.6 判据 |
| `0x02401008` | API 接口未授权 | 让海康给 appKey 勾选该接口白名单 |
| `0x0240101b~1d` | **合作方 IP/MAC 受限** | 加白名单，用**容器出口 IP** |
| `0x02401021/22` | 请求/返回 JSON 解析异常 | 核对字段名与类型 |
| `0x02401030~35/37` | 后端服务不可用 | 会重试；持续失败找基础设施方 |
| `0x02401036/3b` | 接口调用频率受限 | 降频 |
| `0x0240104b` | `api url error` | **签名已通过**，只是路径不存在 |
| `0x00072001` | 必填参数为空 | 补 `orgIndexCode` 等 |
| `0x00072002/03/05` | 参数无效 | 对照文档核字段 |
| `0x00072203/04` | License 受限 | 海康侧 License 未包含该功能 |
| `0x0` / `"0"` | 成功 | `data` 才是业务数据 |

### 5.1.1 业务层（人员资源域）

| 海康 code | 含义 | 处理 |
|-----------|------|------|
| `0x09a05002` | 人员已存在（**不带脸**） | 回查可见性：可见 → 收敛为「已同步」；不可见 → **personId 换代** |
| `0x09a05206` | 人员已存在（**已带脸**） | 同上 |

「人员已存在」有两种码，要分别处理 —— 前者可能是「已建过但照片没传上」，
后者是「连照片都在」。**都不能只看错误码就判失败**，必须回查海康确认人员是否可见。
回收站里的人员**不参与人员查询**，所以「查不到」= 被软删除占用了 ID。

### 5.1.2 两个容易踩的响应形态

- **`code` 是字符串**（成功是 `"0"`，不是数字 `0`）。
- **`data` 可能是裸字符串或数字**（如 `"data":"1"`），不能直接
  `convertValue(data, Xxx.class)` —— 会抛 `no String-argument constructor`。

### 5.2 本地错误码（`HikSyncResultCode`，不出海康）

| 码 | 枚举 | 含义 | retryable（任务层） |
|----|------|------|------------------|
| 700101 | `HIK_CONNECTION_ERROR` | 海康网关连接失败 → 查网络层 | ✅ |
| 700102 | `HIK_HTTP_ERROR` | 海康网关 HTTP 响应异常 / 空响应 / 解析失败 | ✅ |
| 700103 | `HIK_SYNC_FAILED` | 海康同步失败（配置缺失、回查失败等） | ✅ |
| 700104 | `HIK_NOT_ENABLED` | **海康同步未启用** → `hikvision.enabled` 没开 | ❌ |
| 700105 | `HIK_RETRY_EXHAUSTED` | 海康同步重试耗尽 | ❌ |
| 700106 | `HIK_PERSON_NOT_SYNCED` | 人员未同步到海康，无法执行权限操作 | ❌ |
| 700107 | `HIK_PERMISSION_GROUP_NOT_FOUND` | 海康权限组不存在 | ❌ |
| 700110 | `SIGNATURE_INVALID` | 海康签名不正确（0x02401003） | ✅ |
| 700111 | `REQUIRED_PARAM_MISSING` | 必填参数为空（0x00072001） | ✅ |
| 700112 | `BACKEND_UNAVAILABLE` | 后端服务不可用（0x02401030-37） | ✅ |
| 700113 | `LICENSE_LIMITED` | License 受限（0x00072203/4） | ❌ |
| 700114 | `API_NOT_AUTHORIZED` | API 接口未授权（0x02401008） | ❌ |
| 700115 | `IP_NOT_ALLOWED` | 合作方 IP/MAC 受限（0x0240101b-d） | ✅ |
| 700116 | `RATE_LIMITED` | 接口调用频率受限（0x02401036/3b） | ✅ |
| 700117 | `JSON_PARSE_ERROR` | 请求 / 返回 JSON 解析异常（0x02401021-22） | ✅ |
| 700118 | `API_KEY_INVALID` | APPKey 为空 / 合作方不存在（0x02401000/01） | ❌ |
| 0x9999 | `INTERNAL_ERROR` | 海康侧内部错误（未命中映射时的兜底） | ✅ |

另有 4 个通用业务码：`PERSON_NOT_FOUND(1)`、`PERMISSION_DENIED(2)`、`INVALID_PARAMS(3)`、
`SUCCESS(0)`，均 `retryable=false`；兼容旧十进制映射 `100201→PERSON_NOT_FOUND`、
`100202→PERMISSION_DENIED`、`100203→INVALID_PARAMS`。

⚠️ 上表 `retryable` 以代码枚举的字段值为准（例如 `IP_NOT_ALLOWED`、`REQUIRED_PARAM_MISSING`、
`JSON_PARSE_ERROR` 当前标为可重试；`SIGNATURE_INVALID` 也标为可重试），改判定逻辑时先改枚举。

### 5.3 异常 message 的构造坑

`ServiceException(IResultCode, Object...)` 的第二个参数**进不了 `getMessage()`**：
它内部是 `new RuntimeException(code.format(args))`，`format` 走 `StringUtil.format(枚举消息, 参数)`，
只替换枚举消息里的 `{}` 占位符 —— 而错误码枚举的消息全是固定文案、一个占位符都没有，
**detail 被静默丢弃**。

**正确解法是子类化，不是补占位符**：

```java
public class HikSyncException extends ServiceException {
    private final String hikCode;
    // 构造器顺序按代码：code, hikCode, detail
    public HikSyncException(HikSyncResultCode code, String hikCode, String detail) {
        super(code);
        this.hikCode = hikCode;
        // detail 由 getMessage() 拼：super.getMessage() + "：" + detail
    }
    public HikSyncException(HikSyncResultCode code, String detail) {
        this(code, null, detail);
    }
    @Override public String getMessage() { return super.getMessage() + "：" + detail; }
    // 另提供静态 from(Throwable) 遍历 cause 链取 HikSyncException
}
```

⚠️ **别试图给枚举消息补 `{}`**：重试判定依赖「从异常 message 前缀反查错误码」，
补了占位符反而会把重试分类打坏。

---

## 6. 海康错误码与「是否重试」的映射原则

按当前实现的**两层**来理解（HTTP 层只重试 HTTP 5xx / 网络异常；任务层按枚举 `retryable` 或 `IOException`）：

| 类别 | 例 | HTTP 层重试 | 任务层重试（`retryable`） |
|------|----|------------|-------------------------|
| 网络超时 / 连接失败 | 700101 | ✅ 1s/3s/9s | ✅ |
| HTTP 5xx | `0x02401030~35/37` | ✅ 1s/3s/9s | ✅（BACKEND_UNAVAILABLE） |
| 频率受限 | `0x02401036/3b` | ❌（HTTP 200 业务失败不在 client 重试） | ✅（RATE_LIMITED） |
| 签名 / 凭据 / 授权 | `0x02401000~03`、`0x02401008`、`0x0240101b-d` | ❌ | 按枚举：签名 ✅、IP ✅；APIKey/未授权 ❌ |
| 参数 | `0x00072001`（必填为空）✅；`0x00072002/03/05`、`0x02401002` 映射为签名 ❌；`0x0240104b` 未映射 → 任务层按不可重试 | ❌ | 见表 |
| License | `0x00072203/04` | ❌ | ❌ |
| 业务冲突（如 personId 已存在） | `0x09a05002` / `0x09a05206` | ❌ | 先回查可见性：不可见则换代，不进重试 |

⚠️ `fromMessage` 反查不到枚举的 `ServiceException` 在任务层**一律按不可重试**处理；
只有 `IOException` 类型 cause 默认可重试。

**注意 `0x0240104b` 的特殊价值**：它证明签名链路是通的，可以立刻停止排查 AK/SK 与证书。

---

## 7. 响应/失败时怎么读

- 排障先看 `[HikvisionClient]` 的结构化日志：`method / apiPath / status / duration / requestId`
  （成功路径是 **DEBUG** 级别，失败路径 `海康调用失败` / `外呼异常` 是 WARN）。
- `requestId` 留给海康侧查日志（对方支持时直接报给它）。
- 失败时 `X-Ca-Error-Message` 响应头常带网关层的补充信息。
- 若使用 `scripts/hik-api.sh`，它会把 body 打到 stdout、`--- HTTP xxx ---` 与错误码提示打到 stderr，
  便于 `... | jq .` 处理。
