# 联调、上线与运维

> 现场联调与上线操作手册。核心原则：**分层定位，不要一上来就翻业务日志。**

随技能附带的工具：
- `scripts/hik-api.sh` — 出站签名直连（`ping` / `call` / `token`）
- `scripts/hik-capture-sink.py` — 抓真实回调原文（body + headers）
- `scripts/hik-person-id.sh` — personId 派生校验

---

## 1. 四层定位法

海康对接的故障分四层，**自下而上**逐层排除。跨层猜测是联调最大的时间黑洞。

| 层 | 验证什么 | 不通的典型症状 | 验证手段 |
|----|---------|---------------|---------|
| **L1 网络** | 容器/机器 → iSC 能不能连上 | 同步任务一直 RETRY，日志 `海康网关连接失败` | `hik-api.sh ping` |
| **L2 鉴权** | appKey / appSecret / 时间戳 / **IP 白名单** | HTTP 401/403，或 `0x02401003` | `hik-api.sh call POST /artemis/api/resource/v1/org/orgList '{"pageNo":1,"pageSize":1}'` |
| **L3 路径契约** | `/artemis/api/...` 路径对不对、字段名对不对 | HTTP 404，或 `0x0240104b` | `hik-api.sh call ... <已知路径>` / 逐个试路径 |
| **L4 业务链路** | 我方任务落库 → 执行 → 海康侧可见 | 任务 SUCCESS 但海康看不到人 | 触发同步 + 看日志 |

**口诀**：L1 不通别看签名，签名对了别猜路径，路径对了再查业务。

### 两条来自海康的硬约束

| 约束 | 含义 | 对我方的要求 |
|------|------|--------------|
| **回调 5 秒内返回 200** | 否则事件在海康侧积压并重投 | 回调里不能做慢操作 → 「同步首次 + 异步兜底」 |
| **投递语义是 at least once** | 可能重复，也可能因失败超窗而不再重投 | 用 `eventId` 去重 + 定时拉取门禁事件做对账补偿 |

### 关键判读

| 结果 | 含义 | 下一步 |
|------|------|--------|
| HTTP 401/403/404/405 都算「通」 | DNS + TCP + TLS + 端口全通 | 进 L2 |
| HTTP 200 + `code=0` | 签名 OK | 进 L3 |
| HTTP 200 + `code=0x0240101b~1d` | **合作方 IP/MAC 受限** | 最常见的「代码全对但调不通」，加白名单 |
| HTTP 200 + `code=0x0240104b` | `api url error` | **签名已通过**，只是路径不对 |
| HTTP 200 + `code=0x02401003` | 签名不正确 | 见 `protocol.md` §2.6 |

⚠️ **白名单坑**：容器走 NAT 后出口 IP 与宿主机/跳板机不同。
以**容器实际出口 IP** 为准：`docker exec <容器> wget -qO- https://api.ipify.org`。

---

## 2. 联调步骤

### Phase 0 — 环境自检（5 分钟）

```bash
export HIK_BASE_URL="https://isc.example.com"
export HIK_APP_KEY="..."
export HIK_APP_SECRET="..."
# 可选：HIK_ACCESS_TOKEN、HIK_INSECURE=1（默认 -k）、HIK_CA_CERT=/path/ca.pem
```

三项必须与服务端 `hikvision.*` 配置**完全一致**（appSecret 在加密配置）。
再确认 `hikvision.enabled=true` —— 没开的话所有外呼路径直接被守门拦掉：

```bash
docker logs --since 10m <容器名> 2>&1 | grep '海康同步未启用'
```

⚠️ 环境变量文件若是 **CRLF 行尾**，appSecret 会带上 `\r` 导致签名失败。

### Phase 1 — L1 网络连通性

```bash
scripts/hik-api.sh ping
```

手工等价：

```bash
getent hosts isc.example.com
nc -zv -w 5 isc.example.com 443
curl -sS -k -o /dev/null -w 'HTTP=%{http_code}\n' --max-time 15 https://isc.example.com/artemis/
```

**从容器内再测一次**（宿主机通不代表容器通）：

```bash
docker exec <容器名> sh -c 'wget -qO- --timeout=10 https://isc.example.com/artemis/ && echo OK'
```

⚠️ `openjdk-alpine` 镜像**默认没有 curl**，有 BusyBox 版 `wget`。
别直接 `docker exec ... curl` 就判定「没网络」。

### Phase 2 — L2 鉴权

用**最轻的只读接口**验签，别一上来就打人员同步：

```bash
scripts/hik-api.sh call POST /artemis/api/resource/v1/org/orgList '{"pageNo":1,"pageSize":1}'
# 打印我方算的 StringToSign，与海康 0x02401003 回显的逐行对比
HIK_SIGN_DEBUG=1 scripts/hik-api.sh call POST /artemis/api/resource/v1/org/orgList '{"pageNo":1,"pageSize":1}'
```

### Phase 3 — L3 路径与契约

```bash
scripts/hik-api.sh call POST /artemis/api/resource/v2/acsDev/search '{"pageNo":1,"pageSize":10}'
scripts/hik-api.sh call POST /artemis/api/resource/v2/camera/search '{"pageNo":1,"pageSize":10}'
scripts/hik-api.sh call POST /artemis/api/acs/v2/door/events '{"pageNo":1,"pageSize":10}'
scripts/hik-api.sh call POST /artemis/api/<路径> '<body>'
```

权限下发自测（当前代码只封装了 `grant` 走 `auth_config/add`、`revoke` 走 `auth_config/delete`；
`auth_config/search` 与 `auth_config/rate/search` 未封装，仅运维用脚本直查）：

```bash
# 新增权限（resourceIndexCode 用 acsDevIndexCode，不是 doorIndexCode；请求体含 personDatas[].indexCodes + resourceInfos + startTime/endTime，null = 长期有效；响应 data.taskId）
scripts/hik-api.sh call POST /artemis/api/acps/v1/auth_config/add '<权限配置 JSON>'
# 查询权限（代码未封装）
scripts/hik-api.sh call POST /artemis/api/acps/v1/auth_config/search '<查询 JSON>'
# 删除权限（POST，不是 DELETE；与 add 同一套请求体）
scripts/hik-api.sh call POST /artemis/api/acps/v1/auth_config/delete '<删除 JSON>'
# 查配置单进度（failedNum > 0 表示没下发成功；代码未封装）
scripts/hik-api.sh call POST /artemis/api/acps/v1/auth_config/rate/search '<查询 JSON>'
```

### Phase 4 — L4 业务链路

前置：一个**已同步到海康**的人员（业务表里 `hik_person_id` 非空）。

预期日志：

```
[HikSyncTaskPersist] 任务已落库 ...
[HikSyncTaskRecovery] 任务成功 taskId=...
```

排查用 SQL：

```sql
-- 任务堆积（表：pickup_hik_sync_task）
SELECT status, COUNT(*) FROM pickup_hik_sync_task WHERE is_deleted = 0 GROUP BY status;

-- 最近失败详情（error_code 是海康原始 hex；主键列是 task_id 不是 id）
SELECT task_id, person_type, person_id, operation, status, error_code, error_message, create_time
FROM pickup_hik_sync_task
WHERE status IN ('FAILED','RETRY') AND is_deleted = 0
ORDER BY create_time DESC LIMIT 20;

-- 游标不推进 = 拉取失败被当成空（表：pickup_sync_cursor）
SELECT cursor_name, storage_value, last_sync_at FROM pickup_sync_cursor WHERE cursor_name = 'entry_log';
```

### Phase 5 — 回调链路

前置检查：

1. iSC 里已配置事件订阅，`eventDest` 是**我方公网 HTTPS 地址**；
2. 我方网关 / Nginx 未拦截该路径；
3. **回调 path 必须与海康订阅登记的 path 逐字一致**（网关加了前缀就填带前缀的）。

模拟验证（裸报文，模拟 ISC 真实形态）：

```bash
# 用样本报文替换占位符后直接 POST
curl -sS -X POST "https://<biz-domain><callback-path>" \
  -H 'Content-Type: application/json' \
  --data-binary @assets/samples/face-event.json
```

判读（注意两个回调的响应体不同：刷脸回调返回 `R<Boolean>`，AI 回调返回 `R<{forwarded,duplicated}>`）：

| 响应 | 含义 | 下一步 |
|------|------|--------|
| 刷脸 200 + `data=true` | 至少一条事件处理成功 | 查 `pickup_face_event` 应新增行 |
| 刷脸 200 + `data=false` | 全部事件未处理成（人员未匹配 / 停用 / 等） | 看 `[FaceEventCallback]` / `[FaceEvent]` 日志 |
| AI 200 + `data.forwarded>0` | 已转发报警中心 | 报警应新增行 |
| AI 200 + `data.forwarded=0, data.duplicated>0` | 全部命中幂等 | 重复推送，属正常 |
| 400 | 报文不合法 / 缺 eventId / AI 缺租户机构（`AI_EVENT_CONTEXT_MISSING`，retryable=false） | 看 body 的 `msg` |
| 401 | **不应出现**（验签已下线） | 若仍 401，说明部署的还是旧版本（或现场确实带签名） |
| 404 | 网关没放行该 path | 加转发规则，确认 path 前缀 |
| 500 | 刷脸回调缺 `face-event-tenant-id`/`org-code`、下游处理异常；AI 回调转发失败（`AI_EVENT_FORWARD_FAILED`，retryable=true） | 补配置 / 查下游 |

### Phase 6 — 抓真实报文（校准 DTO 的唯一依据）

**不要用自己编的报文当现场依据**。两个路子：

**A. 独立接收器**（把海康的 eventDest 临时指过来）

```bash
python3 scripts/hik-capture-sink.py --port 9099 --out /tmp/captures
# 在海康侧把事件订阅的 eventDest 临时改成 https://<机器地址>:9099/<callback-path>
# 或调用 eventSubscriptionByEventTypes 指过来
```

抓到的每个请求生成 `*.body`（原始请求体）与 `*.meta.json`（method / path / headers / remote），
用完删掉 captures 目录（报文含人脸图片地址 / 证件信息，属敏感数据）。

**B. nginx 留档**（不改海康订阅，线上推荐）

```nginx
log_format hik_ai '$time_iso8601 $request_method $request_uri $status '
                 'sig=$http_x_ca_signature ts=$http_x_ca_timestamp '
                 'key=$http_x_ca_key md5=$http_content_md5 '
                 'ctype=$http_content_type accept=$http_accept date=$http_date '
                 'sh=$http_x_ca_signature_headers body=$request_body';
# 业务 location 里加： access_log /var/log/nginx/hik_ai.log hik_ai;
```

⚠️ `body` 必须放在日志格式的**最后一个字段**，且 JSON 要**单行**（nginx 不转义换行）。
⚠️ nginx 侧独立日志要限权并定期清理。

抓到之后：核对真实字段是否都能映射到 DTO（未知字段靠 `@JsonAnySetter` 的日志发现），
用真报文原文补单测，再重放给回调入口验证。

---

## 3. 日志排查

建议所有海康日志带统一 tag：

```bash
docker logs -f --since 1m <容器名> 2>&1 \
  | grep -E --line-buffered '\[Hikvision|\[HikSync|\[FaceEvent|\[AiEvent|\[AiVideoConfig|\[AiAlarmPicture|\[HikSub'

# 只看错误
docker logs --since 2h <容器名> 2>&1 \
  | grep -E '\[Hikvision|\[HikSync|\[FaceEvent|\[AiEvent' \
  | grep -E 'ERROR|WARN|失败|异常|signature'
```

### 日志 tag 对照表

| tag | 出处 | 内容 |
|-----|------|------|
| `[HikvisionClient]` | 通用客户端 | 每次外呼 path / 状态码 / 耗时 / requestId（成功是 **DEBUG**）；`海康调用失败` / `外呼异常` / 换 token 等是 WARN |
| `海康同步未启用` | 通用客户端守门（WARN） | `enabled=false` 拒绝外呼 |
| `[HikSync]` | 同步业务服务 | 建人/换代/回填 faceId/权限 |
| `[HikPersonClient]` | 人员客户端 | 建人、人脸、回查 |
| `[HikPermission]` | 权限客户端 | 授权/回收 |
| `[HikSyncTaskPersist]` | 任务落库 | 写入 DB / 立即任务 |
| `[HikSyncTaskRecovery]` | 任务执行器 | 领取、重试、失败、跳过 |
| `[HikSyncAdmin]` | 手动同步接口 | `POST /pickup/admin/hik/...` |
| `[HikSyncAlarm]` | 告警 Job | 失败告警（仅日志） |
| `[HikvisionDoorEvent]` | 门禁事件客户端 | 拉取记录 |
| `[EntryLogSync]` / `[EntryLogSyncJob]` | 门禁事件同步 | 游标、分页、失败告警 |
| `[FaceEventCallback]` | 刷脸回调入口（INFO 完整报文） | 收报文、拒收原因 |
| `[FaceEvent]` | 刷脸事件落库/幂等 | — |
| `[FaceEventDispatch]` | 短时出门权限下发/回收 | — |
| `[FaceEventCompensation]` | 补偿 Job | 待补偿条数、过期回收 |
| `[AiEventCallback]` | AI 回调入口（INFO 完整报文） | 收报文、转发结果 |
| `[AiEventIngest]` | AI 入库 | 幂等、租户机构、摄像头匹配 |
| `[AiEventDedup]` | AI 幂等 Redis | fail-open 放行 / 写标记失败 |
| `[AiEventIdentity]` | AI 回调身份注入 | Job 身份头 |
| `[AiVideoConfig]` | 摄像头匹配 | indexCode → 视频配置 |
| `[AiAlarmPicture]` | 抓拍图转存 | 换直链、下载、转存结果 |
| `[HikEventSubscription]` | 订阅客户端 | 订阅/退订/查询 |
| `[HikSub:<域>]` | 订阅服务/注册器 | 补订阅、冲突码、跳过 |
| `[HikSubJob]` | 订阅巡检 Job | 注册未成功汇总 |
| `[HikFaceImageProvider]` / `[HikFaceImageLoader]` | 人脸源图加载 | 下载/校验失败 |
| `[PhotoCompressor]` / `[PickupPhoto]` / `[PhotoImport]` | 照片落库与压缩 | 尺寸/格式校验 |

### 打开 DEBUG 看签名细节

```yaml
logging:
  level:
    <你的包>.integration.hikvision: DEBUG
    com.hikvision.artemis.sdk: DEBUG      # 官方 SDK：打完整 StringToSign
```

⚠️ 排查完**务必关回去**：SDK 的 DEBUG 日志带 `stringBody=`，可能含 base64 人脸照片。

---

## 4. 清场：把某人从海康彻底清掉

当前代码的 DELETE 任务实际只做「回收权限 → `person/batch/delete`」：
- 学生：`revokeStudentPermission`（进门 `enter-resources` + 出门 `exit-resources`）→ `batchDelete`；
- 家长：`revokeStudentsExitPermission`（关联学生出门）→ `revokeParentPermission`（家长进门）→ `batchDelete`。
代码**未单独调用** `face/single/delete`（人员删除时海康侧人脸随人员处理；如需手工清理可显式删脸）。

运维手工清场顺序（需要时）：

```
① POST /api/acps/v1/auth_config/delete       先按设备撤权限（POST，不是 DELETE）
② POST /api/resource/v1/face/single/delete   再删人脸（可选，代码删除链路未调用）
③ POST /api/resource/v1/person/batch/delete  最后删人员
```

为什么不能只删人员：人员删除是**软删除**（进回收站），但 ACL 里残留的权限配置不会跟着消失 ——
留着等于「人已删却仍能刷脸开门」。

⚠️ **软删除不释放 personId**：删掉 `"1"` 后再用 `"1"` 建人仍返回「人员已存在」。

---

## 5. 上线清单

### 5.1 配置之外还要做的配套项

⚠️ **唯一需要重启才能生效的配置是超时**：官方 SDK 的超时是**全局静态且首次调用即缓存**，
改 `connect-timeout-ms` / `read-timeout-ms` 必须重启进程。其余配置热更新 ≤30s 生效。

**网关放行回调路径**（路径以项目配置为准，下例为参考）：

| 回调 | 方法与路径 |
|---|---|
| 家长刷脸事件 | `POST /api/pickup/callbacks/face-event` |
| AI 分析事件 | `POST /api/hikvision/callbacks/ai-event` |

若前置网关给业务路径加了统一前缀（如 `/tiji`），配置里的 callback-path 必须填**带前缀**的，
且与海康订阅登记的 path 完全一致，否则回调全量进不来。

**若回调已下线验签（现场推送不带签名头），必须在网关按海康出口 IP 做白名单**：

```nginx
location /api/pickup/callbacks/face-event { allow <海康出口IP>; deny all; proxy_pass ...; }
location /api/hikvision/callbacks/ai-event  { allow <海康出口IP>; deny all; proxy_pass ...; }
```

这是无鉴权回调的**唯一**安全边界，必须做。

**定时任务（XXL-Job 等）需注册**：

| jobHandlerId | 作用 | 建议 cron |
|---|---|---|
| `entryLogSyncScan` | 门禁事件同步 | `0/30 * * * * ?` |
| `hikSyncTaskRecoveryScan` | 同步任务恢复 | `0/30 * * * * ?` |
| `hikSyncAlarmScan` | 同步失败告警 | `0 0 * * * ?` |
| `faceEventCompensationScan` | 刷脸权限补偿 | `0 0/5 * * * ?` |
| `abnormalDetectionScan` | 异常识别 | `0 * * * * ?` |
| `aiEventSubscriptionScan` | 事件订阅巡检（补订新增事件码） | `0 0/10 * * * ?` |

⚠️ 调度中心按 handlerId 绑定任务，**改名会让线上任务找不到处理器**。
⚠️ cron 常是 **Quartz 方言**（6 位），不是 Spring 的 5 位。

### 5.2 上线后验证

```bash
# 1. 启动自检
docker logs --since 5m <容器名> 2>&1 | grep HikvisionProperties

# 2. 订阅注册结果
docker logs --since 15m <容器名> 2>&1 | grep -E '\[HikSub'
```

| 日志关键字 | 含义 |
|-----------|------|
| `[HikSub:<域>] 补订阅成功` | 已补订（结果 `SUBSCRIBED` / `PARTIAL_CONFLICT`） |
| `[HikSub:<域>] 海康侧订阅已是目标状态，无需变更` | 正常（`ALREADY_OK`） |
| `[HikSub:<域>] 配置不全，跳过注册` | 缺 `eventDest`（callback-url）或 `eventTypes` |
| `[HikSub:<域>] 未开启自动注册` | `*-subscribe-enabled=false` |
| `[HikSub:<域>] 目标事件码已订阅到其它回调地址` | 冲突码，需人工处理（**不自动退订**，未冲突码照常补订） |
| `[AiEventIngest] 未配置租户/机构` | 缺 `ai-event-tenant-id` / `ai-event-org-code`（回调返回 400） |
| `[AiEventIngest] 海康 indexCode 未匹配到平台摄像头` | 平台视频配置的 `video_sn` 与海康 cameraIndexCode 对不上 |
| `[AiEventIngest] 报文含未识别字段` | 按提示补 `@JsonAlias` |
| `[FaceEventCallback] 未配置 hikvision.face-event-tenant-id / face-event-org-code` | 刷脸回调缺租户配置（返回 500） |

---

## 6. 应急开关

```yaml
hikvision:
  enabled: false
```

30s 内全链路停止外呼：门禁事件同步停、权限下发停、同步任务不再领取；
**PENDING 任务保留在 DB**，下次开启自动恢复，不会丢。

```bash
docker logs --since 2m <容器名> 2>&1 | grep '海康同步未启用'
```

**任务表清空**（积压过多时）：

```sql
UPDATE <prefix>_hik_sync_task SET is_deleted = id
WHERE status IN ('FAILED','RETRY') AND create_time < DATE_SUB(NOW(), INTERVAL 7 DAY);
```

**人脸照片尺寸**（30s 内生效）：

```yaml
hikvision:
  face-min-bytes: 10240     # 海康规格下限 10KB
  face-max-bytes: 204800    # 海康规格上限 200KB
```

只接受 JPG（magic bytes `FF D8 FF`）。超限或格式不符时，该人员按「不带 faces」建/改，
人员同步本身不失败；日志会打印实际字节数与当前生效的上下限。

---

## 7. 高频问题速查

| 现象 | 根因 | 处理 |
|------|------|------|
| 同步任务一直 PENDING | 恢复 Job 没注册 / `enabled=false` | 检查定时任务 + 配置 |
| 外呼 401/403（代码看着没问题） | **出口 IP 不在白名单**（`0x0240101b~1d`） | 用容器出口 IP 加白 |
| 外呼 404 | 路径前缀不对 | `raw` 逐个试；注意 `0x0240104b` 同义 |
| 外呼 200 但 `code != 0` | 业务层：orgIndexCode 不存在、设备号填错、appKey 未勾接口 | 核对参数与授权 |
| 签名怎么都对不上 | 见 `protocol.md` §2.6 | 比对海康回显的 StringToSign |
| `Token is invalid` | 写接口要 `access_token` 头 | `scripts/hik-api.sh token --export` |
| 回调 401（验签已下线时） | 部署的还是旧版本 | 重新发版 |
| 回调 404 | 网关没放行该 path | 加转发规则；确认 path 前缀 |
| 回调 500 | 租户/机构未配 | 补 `*-tenant-id` / `*-org-code` |
| 回调 200 但没数据 | 事件 ID 重复 / 人员未匹配 / 人员停用 | 看 `msg` 与日志 |
| 权限接口 success 但开不了门 | `resourceIndexCode` 填了 `doorIndexCode` 而非 `acsDevIndexCode`；配置单 `failedNum>0` | 改用设备号；查配置单进度 |
| 门禁事件拉取一直空 | 游标不推进 / 过滤条件把事件滤光 / 海康侧本身没数据 | 查游标表 |
| 改了配置没生效 | 热更新最长 30s | 触发一次同步验证 |
| 大屏图片裂图 | 海康图片地址带 digest 过期 / picUri 相对地址 | 确认 `ai-picture-archive=true` 且回调时转存成功 |
| 报警入库但无责任部门 | 平台视频配置填的不是海康 cameraIndexCode | 用摄像头列表接口比对 |
| personId 查不到 | personId 是服务端生成的 UUID，不是业务主键 | 查业务表的 `hik_person_id` 列 |
| 建人报「人员已存在」 | 可能被回收站占用了 ID | 按该 personId 回查：可见 → 收敛为已同步；不可见 → 换代数重建 |
| 海康侧明明有这个人，我方查不到 | 人员是软删除进了回收站，**不参与人员查询** | 用「换代」派生新 personId 重建 |
| 改了超时配置没生效 | SDK 超时是全局静态且首次调用即缓存 | **必须重启进程** |
| 任务在 RETRY 里无限循环、进不了 FAILED | 错误信息超列宽导致事务回滚 | 检查 `error_message` 列长与拼接逻辑（先预留后缀长度再截断） |
| 授权成功但闸机不开门 | 只有人脸没有权限 / 只有权限没有人脸 | 两者都要成立，见 `architecture.md` §7.8 |

---

## 8. 新增一个事件类型的操作（零代码）

1. **拿码值**：事件码随实例/版本变化，**必须现场实测**
   （AI 事件域不在门禁事件查询接口里，得用 `scripts/hik-capture-sink.py` 抓真实推送读 `eventType`）。
2. **改一个列表**：`hikvision.<域>-event-types` 加码 → 配置热更新 ≤30s →
   巡检任务 ≤10min 自动补订，**不用改代码、不用发版**。
3. **显示名**：码值没登记到枚举时，报警类型自动用海康报文的 `eventTypeName`（不会丢事件）。
   只有要自定义显示名或分报警等级时才改枚举（需发版）。

⚠️ 批量新增前先验证订阅接口能一次吃多个码：
`POST /artemis/api/eventService/v1/eventSubscriptionByEventTypes` 一次传多个 `eventTypes`。
若海康只认单值，需拆成多次调用。

---

## 9. 新增一个 AI 摄像头 / 责任部门匹配

- 平台侧视频配置（如 `video_sn`）必须填**海康摄像头 `indexCode`**（`srcIndex` / `targetAttrs.cameraIndexCode`）。
- 填成 `parentIndexCode` / `deviceIndexCode`（上级一体机）会静默失效：报警入库但没有责任部门。
- 用 `POST /artemis/api/resource/v2/camera/search` 拉摄像头清单与平台已填值比对。
- AI 事件**不携带视频流地址**，关联不靠流地址。
