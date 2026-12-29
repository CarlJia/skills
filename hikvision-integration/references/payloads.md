# 回调真实报文、字段拼法与图片固化

> 建模入站回调前必读。**不要照官方文档示例写 DTO** —— 文档示例常是扁平的，
> 现场推送却是三层嵌套，且字段位置、大小写会随平台版本变化。

随技能附带两份真结构样例（占位符版）：

- `assets/samples/face-event.json` — 门禁刷脸事件
- `assets/samples/ai-event.json` — AI 分析事件

---

## 1. 为什么必须抓真报文

曾经发生过的事故：AI 事件 DTO 按文档示例写扁（`eventId` / `happenTime` / `srcIndexCode`
直接挂根上），Jackson 只认得 `method` / `params`，于是 `eventId` 恒为 null，
**每条推送都走「缺幂等键 → 拒收」**，报警中心一条都没有。

正确做法：用 `scripts/hik-capture-sink.py` 把海康的 `eventDest` 临时指到接收器（或 nginx 留档），
抓一条真实推送再建模；单测也要用**真报文原文**，不要手写扁平 JSON。

---

## 2. 门禁刷脸事件推送（三层嵌套）

```json
{
  "method": "OnEventNotify",
  "params": {
    "ability": "event_acs",
    "events": [{
      "eventId": "E1BEFC27-...",
      "eventType": 196893,
      "happenTime": "2019-05-23T09:51:09.000+08:00",
      "srcIndex": "73fc53c9...",
      "srcName": "2604_zhy_门2",
      "srcType": "door",
      "data": {
        "ExtEventCode": 196893,
        "ExtEventPersonNo": "a8f70815...",
        "ExtEventInOut": 0,
        "ExtEventIdentityCardInfo": { "IdNum": "342623...", "Name": "李四" }
      }
    }],
    "sendTime": "2019-05-23T09:51:05.000+08:00"
  }
}
```

要点：

- `params.events[]` 是数组，**一条推送可能带多条事件** → 必须展平，每条独立判重、独立处理。
- 事件码 `eventType` 随平台实例/版本变化（见 `architecture.md` §1.4），不要硬编码；
  实测形态：官方文档写 196608/196609，现场是 **196893**（`acs.acs.eventType.successFace`）。
- 人员标识见 §6。

---

## 3. AI 分析事件推送

真报文（iSecure Center 现场抓取）：

```json
{
  "method": "OnEventNotify",
  "params": {
    "ability": "event_rule",
    "events": [{
      "eventId": "1739630B-DD25-6C4B-9C98-EECCBDD6FEF9",
      "eventType": 131586,
      "happenTime": "2026-11-03T15:54:56.000+08:00",
      "srcIndex": "2da735d34ed04298804d1c9f008ff17d",
      "srcName": "Camera 01",
      "srcParentIndex": "0c3fd8a11b634374a1685c4e8fd5abfe",
      "srcType": "camera",
      "data": {
        "channelID": 44,
        "channelName": "Camera 01",
        "ipAddress": "192.168.1.3",
        "eventDescription": "regionEntrance",
        "eventType": "regionEntrance",
        "regionEntrance": [{
          "imageUrl": "http://192.168.1.230:6120/pic?...",
          "targetAttrs": { "cameraIndexCode": "2da735d3...", "deviceIndexCode": "0c3fd8a1..." },
          "taskInfo": { "ruleName": "" }
        }]
      }
    }],
    "sendTime": "2026-11-03T15:54:59.344+08:00"
  }
}
```

> 这是较早形态（只有 `imageUrl`）；后续现场出现 `picUri` + `targetAttrs.imageServerCode`
> 的形态（见 §7），不要把单一样本当唯一形态。

### 3.1 字段拼法坑

| 语义 | 海康原文 | 坑 |
|------|----------|-----|
| 事件发生时间 | `happenTime`（**无 d**） | 只认 `happenedTime` / `eventTime` 会取空 |
| 摄像头 indexCode | `event.srcIndex` | 不是 `srcIndexCode` |
| 设备 indexCode | `event.srcParentIndex` | 新增字段 |
| 通道 id | `data.channelID`（**大写 ID**） | 不是 `channelId` |
| 设备 IP | `data.ipAddress` | 不是 `deviceIp` / `srcIp` / `ip` |
| 事件码 | `event.eventType` = 131586（数值） | 与 `data.eventType` = `"regionEntrance"`（字符串）**是两个东西** |
| 抓拍图（相对地址） | `data.<算法名>[].picUri` | 以 `/` 开头，本身不可访问，须调「获取视频事件的图片」换直链 |
| 图片存储服务器 | `targetAttrs.imageServerCode` | 换直链接口的 `svrIndexCode` 入参；元素级 `svrIndexCode` 仅兜底 |

### 3.2 算法数组与 targetAttrs

- `data.regionEntrance[]` —— **数组名就是算法名**（`regionEntrance` / `lineCrossing` /
  `intrusion` / `fireDetection` …），随平台版本变化、无法穷举。
  不能按算法名硬编码，统一用 `@JsonAnySetter` 收进 `extra`，再由专门提取器取
  `imageUrl` / `picUri` / `picSvrIndexCode` / `targetAttrs.cameraIndexCode` /
  `targetAttrs.deviceIndexCode` / `taskInfo.ruleName`。
- `targetAttrs` 的 key 大小写在不同版本里不一致，取值一律**忽略大小写**，
  否则会静默取到 null（表现为「报警没有图」「摄像头匹配不上」）。
- **海康 AI 分析事件不携带视频流地址**（`videoUrl` 恒为 null）；
  摄像头关联靠 `srcIndex` 匹配平台视频配置的 `video_sn`，不靠流地址。
- 摄像头 `indexCode` 要填进平台的视频配置，填成 `parentIndexCode`（上级一体机）会静默失效：
  报警入库但没有责任部门。

---

## 4. 建模四层（协议与业务解耦）

| 层 | 类 | 职责 |
|----|----|------|
| 协议模型 | `XxxCallbackDTO` | 按真实报文结构建模 + 平铺形态兜底；算法数组进 `extra` |
| 扁平模型 | `XxxEventRecord` | 一条事件的归一字段，与报文结构解耦 |
| 展平器 | `XxxFlattener` | 嵌套 → `List<XxxEventRecord>`，取值规则集中一处 |
| 算法明细提取 | `XxxAlgoDetailExtractor` | 从 `extra` 的算法数组里取值，大小写不敏感 |
| 业务转换 | `XxxConverter` | `XxxEventRecord` → 业务命令对象 |

配套要求：

- 未知字段用 `@JsonAnySetter` 收进 `extra` 并打日志 —— 现场拿到真报文后按日志补 `@JsonAlias`，
  **别名不得与其它字段的主名重名**（Jackson 会判属性冲突）。
- 事件类型枚举在码值未登记时用报文里的名称字段（如 `eventTypeName` / `data.eventDescription`）
  兜底，换平台换了码表也不会丢事件。
- 接口返回值要能表达「一条推送多条事件」的结果：AI 回调返回 `forwarded` / `duplicated` 计数；
  刷脸回调返回 `R<Boolean>`（至少一条事件处理成功为 true）。

---

## 5. 事件幂等（按单条事件）

- 幂等键：`eventId`，**缺 eventId 直接 400 拒收**（刷脸回调：报文解析不出事件 → 400；AI 回调：展平后单条缺 eventId → `AI_EVENT_INVALID` 400）。
- 粒度：**单条事件**，不是整条推送。
- 判定顺序：先查重 → 处理副作用 → **副作用成功后再写幂等标记**（先写标记会导致失败的转发被永久挡住）。
- 数据库唯一索引或 Redis TTL 二选一；Redis 方案必须 **fail-open**（Redis 挂了不能静默丢报警）。
- 下游消息中心对报警通常不做重复抑制，幂等必须由接入侧承担。
- 回调 5 秒内必须返回 200；重处理交给补偿 Job。

---

## 6. 人员标识的双键匹配

```
data.ExtEventPersonNo（普通门禁设备上常为 "0"，视为没有）
  → data.ExtEventIdentityCardInfo.IdNum（海康原文末尾常带空格，必须 trim）
```

匹配顺序：

1. 先按业务侧保存的 `hik_person_id`（personId = `ExtEventPersonNo`）查；
2. 查不到再按 `id_card`（= `IdNum.trim()`）查。

---

## 7. 抓拍图的两种失效形态与固化流程

### 7.1 两种形态

| 形态 | 报文字段 | 例子 | 失效方式 |
|------|----------|------|----------|
| A | `data.<算法名>[].imageUrl` | `http://192.168.1.230:6120/pic?ad00=...` | 加密串带 digest，随事件生成时间失效（现场观测分钟级） |
| B | `data.<算法名>[].picUri` | `/pic?9dd351ia3-...`（相对地址） | 不带主机，本身不可访问；须先换直链 |

形态 B 的坑：换直链接口（海康「获取视频事件的图片」，`POST /artemis/api/video/v1/events/picture`，
body `{svrIndexCode, picUri}` → 取 `data.picUrl`）要求 `svrIndexCode` 入参。
接口文档 demo 里它和 `picUri` 同级，**现场报文里没有** ——
实际值在算法数组元素的 `targetAttrs.imageServerCode`（元素级 `svrIndexCode` 仅兜底）。
照文档找同级字段会永远取到空，换链被跳过并打 WARN。

### 7.2 固化流程（回调线程内同步完成）

```
海康回调 → 展平器取出图片引用（imageUrl 或 picUri）+ imageServerCode
        → 图片填充器
            ① 形态判定：
               - http(s):// 开头            → 形态 A，直接进 ③
               - / 开头（相对 picUri）      → 形态 B，先 ②
               - 其它（数字附件 id / base64）→ 已是平台侧内容，原样透传
            ② resolveEventPictureUrl(svrIndexCode, picUri)
               POST /artemis/api/video/v1/events/picture
               body = {svrIndexCode, picUri} → data.picUrl 直链
               （svrIndexCode 取 targetAttrs.imageServerCode）
            ③ 下载（默认 3s 超时、5MB 上限）
            ④ 校验 magic bytes（不校验会把 {"ErrorCode":"12724"} 当图片存进去）
            ⑤ 存附件服务 → attachId
            ⑥ 回填平台自己的预览地址（不校验 token，<img src> 可直接加载）
        → 转发消息中心
```

设计取舍：

- **换直链在「转存开关」判断之前执行**：即使 `ai-picture-archive=false`，
  相对 picUri 也会先换成直链再透传 —— 相对地址连「短暂可看」都做不到。
- **形态判定只用「是否 http / 是否 `/` 开头」**：以 `/` 开头且能取到 `picSvrIndexCode`
  才真正发换链外呼；数字附件 id 等原样透传。若未来要支持裸 base64（JPEG 编码后以 `/9j/` 开头），
  形态判定需要重新审视；平台侧 base64 一般以 data URI 形态传入，不以 `/` 开头。
- **必须在回调线程同步做**：回调那一刻是唯一「图还在、地址还有效」的时刻；
  异步做要么图已失效，要么进程重启永久丢图。
- **失败不阻断报警**：换直链失败、下载失败、附件服务不可用、不是图片时，退回原始引用并打 WARN。
  但回退值是相对 picUri 或过期直链时大屏仍会裂图 —— 失败只是降级不是修复，要靠日志发现。

### 7.3 配置

| 配置 | 默认 | 说明 |
|------|------|------|
| `hikvision.ai-picture-archive` | `true` | 关掉 = 换直链后仍透传海康地址（直链同样会过期） |
| `hikvision.ai-picture-max-bytes` | `5242880` | 超过上限不转存，保留换链后的地址 |
| `hikvision.ai-picture-timeout-ms` | `3000` | 下载超时；一次回调里「换直链 + 下载」两次网络调用，别设太大 |

### 7.4 排查口径

- 日志搜 `[AiAlarmPicture]`：换链成功 / 失败原因 / 转存 attachId / 下载失败 / 不是图片（`ErrorCode=12724` 即过期）。
- `scripts/` 里没有内置扫描工具时，把时间窗口内出现过的地址按年龄逐个 GET：
  **新的能取、老的取不到 ⇒ 过期；连刚推来的都取不到 ⇒ 地址/服务本身的问题**
  （`HTTP 000` = 网络不通；`12724` 且很新 = digest 与原地址绑定或地址被改写）。
- 注意：`http://<图片服务>:6120/pic?...` 可能 301 到同路径 6040 端口，查询串原样保留，
  跟随后仍返回 `12724`。
- 连通的抓图服务端口问题常见为 `SSLHandshake` / `UnknownHost` 等下载异常类型。
