# Skills

本仓库收录三个可独立使用的本地 Skill，并在文末说明推荐的第三方插件 Skill 与 MCP 工具。第三方内容仅保留文档说明，不会自动下载或打包进本仓库：

| Skill | 用途 | 运行环境 |
|---|---|---|
| [`lanhu-monitor`](#lanhu-monitor) | 监控蓝湖 Axure 原型版本变化，提取页面字段，与研发任务清单比对并生成变更报告 | Python 3.10+ |
| [`wecom-key`](#wecom-key) | 在 macOS 上解析企业微信本地数据库密钥并校验可用性，不导出聊天内容 | macOS、企业微信 5.x、Xcode Command Line Tools |
| [`hikvision-integration`](#hikvision-integration) | 对接海康 iSecure Center Artemis 开放平台，覆盖签名、回调、订阅、数据同步、personId 和联调排障 | Bash、curl、OpenSSL、Python 3；可选 jq |

> 三个 Skill 都只在本地运行。使用前请确保你拥有相关账号和数据的访问权限；不要将 Cookie、密钥或数据库文件提交到 Git 仓库。

## 通用安装

```bash
git clone https://github.com/CarlJia/skills.git
cd skills
```

后文命令默认在当前仓库根目录执行。也可以把三个目录分别复制到 `~/.claude/skills/`，作为 Claude Skill 使用。

---

## lanhu-monitor

蓝湖 Axure 原型监控与差异比对工具。它将“检测更新 → 下载原型 → 提取字段 → 与研发任务清单比对 → 同步变更日志”封装为命令行工作流。

### 功能

- 检测蓝湖 Axure 原型是否有新版本。
- 下载原型资源并提取页面文字、placeholder、alt、注释等字段。
- 与 Markdown 研发任务清单比对新增、删除、修改字段和产品批注。
- 生成 JSON / Markdown 差异报告，并将报告同步到任务清单。
- 根据蓝湖 URL 导出完整原型 Markdown 文档。

### 前置条件

- Python 3.10 或更高版本。
- 已登录蓝湖，并准备有效的 `LANHU_COOKIE` 环境变量。
- 一份 Markdown 格式的研发任务清单。
- 如需解析 YAML 配置文件，安装 PyYAML：

```bash
python3 -m pip install pyyaml
```

### 1. 准备工作目录和配置

建议在一个独立项目目录中管理配置、任务清单和输出，避免污染 Skill 仓库：

```bash
mkdir -p ~/lanhu-project
cd ~/lanhu-project
cp /path/to/skills/lanhu-monitor/lanhu_monitor.example.yaml ./lanhu_monitor.yaml
```

将 `lanhu_monitor.yaml` 中的 `tid`、`pid`、`image_id`、`core_pages` 和 `research_md` 替换为实际项目值。主要配置项如下：

```yaml
project:
  tid: "你的蓝湖 team id"
  pid: "你的蓝湖 project id"

targets:
  - name: "家长接送系统"
    image_id: "你的 Axure 文档 image id"
    core_pages:
      - "学生信息管理"
      - "家长信息管理"

research_md: "./研发任务清单.md"
state_file: ".lanhu_state.json"
output_dir: "./lanhu_diff_output"
```

### 2. 配置蓝湖 Cookie

1. 浏览器打开并登录 <https://lanhuapp.com>。
2. 按 `F12` 打开开发者工具，切换到 `Network` 面板。
3. 刷新页面或触发任意 XHR 请求。
4. 复制请求头中的完整 `Cookie` 值。
5. 在当前 Shell 中设置环境变量：

```bash
export LANHU_COOKIE='从浏览器复制的完整 Cookie'
```

不要将 Cookie 写入配置仓库或提交到 Git。CI 环境请使用 Secret 注入。

### 3. 常用命令

以下命令中的 `LANHU_SCRIPT` 指向本仓库中的脚本：

```bash
LANHU_SCRIPT="/path/to/skills/lanhu-monitor/scripts/lanhu_diff.py"
```

#### 检测原型更新

```bash
python3 "$LANHU_SCRIPT" detect --config ./lanhu_monitor.yaml
```

输出当前版本、本地记录版本以及是否发生变化。

#### 下载并提取原型字段

```bash
python3 "$LANHU_SCRIPT" extract --config ./lanhu_monitor.yaml
```

主要输出：

- `lanhu_diff_output/full/`：下载的原型资源。
- `lanhu_diff_output/extracted.json`：按页面组织的字段列表。
- `lanhu_diff_output/core_pages_text.md`：核心页面文字摘要。

#### 与研发任务清单比对

```bash
python3 "$LANHU_SCRIPT" diff --config ./lanhu_monitor.yaml
```

主要输出：

- `lanhu_diff_output/diff_report.json`：结构化差异。
- `lanhu_diff_output/diff_report.md`：人类可读的变更报告。

报告包含新增字段、删除字段、文案修改和产品批注。

#### 同步变更到研发任务清单

```bash
python3 "$LANHU_SCRIPT" sync --config ./lanhu_monitor.yaml
```

该命令会将差异报告追加到研发任务清单的“变更日志”章节，并更新 `.lanhu_state.json` 中记录的版本号。

#### 一键执行完整流程

```bash
python3 "$LANHU_SCRIPT" all --config ./lanhu_monitor.yaml
```

执行顺序为：`detect → extract → diff → sync`。

#### 根据 URL 导出完整原型文档

```bash
python3 "$LANHU_SCRIPT" dump \
  --url "https://lanhuapp.com/web/#/item/project/product?tid=xxx&pid=xxx&docId=xxx" \
  --output ./家长接送系统.md
```

可选参数：

- `--download-resources`：额外下载 CSS、JS 和图片资源。
- `--output, -o`：指定输出的 Markdown 文件路径。

导出文档包含来源信息、版本、页面总数、Master 导航结构、目录以及各页面文字。

### 输出目录示例

```text
lanhu-project/
├── lanhu_monitor.yaml
├── 研发任务清单.md
├── .lanhu_state.json
└── lanhu_diff_output/
    ├── extracted.json
    ├── core_pages_text.md
    ├── diff_report.json
    ├── diff_report.md
    └── full/
```

### 注意事项

- 图片中的文字、CSS 背景图和部分动态渲染内容可能无法自动提取。
- 字段比对依赖研发任务清单的章节和命名方式，复杂项目可能需要人工复核。
- Cookie 失效后需要重新从浏览器获取。
- 更多实现细节和已知局限见 [`lanhu-monitor/SKILL.md`](lanhu-monitor/SKILL.md)。

---

## wecom-key

macOS 企业微信本地数据库密钥解析与校验工具。它从运行中的企业微信进程提取候选材料，推导各数据库密钥，并验证密钥是否能够解密对应数据库页。

> 本 Skill 只处理密钥，不导出聊天内容。密钥字节只允许存在于内存和权限为 `0600` 的本地文件中，禁止打印到终端、对话或日志。

### 前置条件

- macOS。
- 企业微信 5.x，并已登录目标账号。
- 已安装 Xcode Command Line Tools，确保 `lldb` 可用。
- 企业微信数据目录存在：

```text
~/Library/Containers/com.tencent.WeWorkMac/Data/Library/Application Support/WXWork/Data
```

### 1. 设置脚本目录

```bash
BASE="/path/to/skills/wecom-key/scripts"
DATA_ROOT="$HOME/Library/Containers/com.tencent.WeWorkMac/Data/Library/Application Support/WXWork/Data"
```

### 2. 检查运行环境

```bash
pgrep -x '企业微信' >/dev/null || echo "[缺] 企业微信未运行"
command -v lldb >/dev/null || echo "[缺] lldb（需 Xcode 命令行工具）"
[ -d "$DATA_ROOT" ] || echo "[缺] 企微数据目录不存在"
```

三项均无 `[缺]` 输出后再继续。若企业微信未运行，请先启动并登录。

### 3. 抓取并推导密钥

在抓取过程中，需要在企业微信里点开任意一个聊天，以触发数据库读取和页密钥派生。

#### 主方案：断点抓取

```bash
"$BASE/capture_key.sh" --seconds 90
```

脚本会自动调用密钥推导逻辑，生成：

- `~/.config/wecom/cap.json`：候选材料。
- `~/.config/wecom/dbkey.json`：各数据库密钥参数，权限应为 `0600`。

#### 备选方案：内存结构扫描

如果断点方案没有抓取到候选：

```bash
"$BASE/scan_key.sh"
```

该方案会让企业微信短暂暂停，数秒后恢复。

#### 单独重新推导密钥

已有 `cap.json`、但需要重新生成 `dbkey.json` 时：

```bash
python3 "$BASE/wecom_keyderive.py" \
  --captures "$HOME/.config/wecom/cap.json" \
  --db-root "$DATA_ROOT" \
  --out "$HOME/.config/wecom/dbkey.json"
```

### 4. 校验密钥

```bash
python3 "$BASE/check_keys.py"
```

只输出每个账号是否可解密以及候选序号，不输出密钥内容。退出码 `0` 表示至少一个账号可用，退出码 `1` 表示全部失败。

只校验指定账号：

```bash
python3 "$BASE/check_keys.py" --account <账号ID>
```

### 5. 可选自检

```bash
python3 "$BASE/selftest_wxsqlite3.py"
python3 "$BASE/selftest_derive.py"
```

用于验证 wxSQLite3 加解密和密钥推导链路是否正常。

### 输出与权限

```text
~/.config/wecom/
├── cap.json          # 候选材料
└── dbkey.json        # 各库密钥参数，权限 0600
```

建议目录权限：

```bash
chmod 700 ~/.config/wecom
chmod 600 ~/.config/wecom/cap.json ~/.config/wecom/dbkey.json
```

### 安全约束

- 禁止使用 `cat`、`echo` 或日志打印 `cap.json`、`dbkey.json` 或任何密钥材料。
- 不要将 `~/.config/wecom/` 提交到 Git 或上传到外部服务。
- 本 Skill 不导出聊天明文；如需后续解密或周报处理，应在另一个明确授权的工作流中进行。
- 抓取失败、版本不匹配或密钥校验失败时，先查看 [`wecom-key/references/troubleshooting.md`](wecom-key/references/troubleshooting.md)。
- 加密格式和算法细节见 [`wecom-key/references/algorithm.md`](wecom-key/references/algorithm.md)。

---

## hikvision-integration

海康威视 iSecure Center（ISC）Artemis 开放平台对接 Skill。它将出站 HMAC 签名、事件回调、事件订阅、数据同步任务、`personId` 派生、人脸与抓拍图处理，以及 L1–L4 联调排障整理成可执行流程。

### 适用场景

- 对接海康门禁、刷脸、AI 事件和组织人员数据。
- 排查 Artemis 签名、网关 Token、回调验签和事件订阅问题。
- 定位 `0x02401003`、`0x0240104b`、`0x09a05002` 等海康错误码。
- 设计跨系统人员、权限和抓拍数据的同步任务。

### 前置条件

- 已确认对方是 iSecure Center OpenAPI 网关，并知道是否有 `/artemis` 路径前缀。
- 已获取 `appKey` / `appSecret`，并配置接口权限和调用方出口 IP 白名单。
- 准备可用的 Bash、curl、OpenSSL 和 Python 3；推荐安装 `jq`。
- 事件码、回调签名头和官方 SDK 可用性需要以现场实测为准。

### 配置环境变量

```bash
export HIK_BASE_URL="https://isc.example.com"
export HIK_APP_KEY="你的 appKey"
export HIK_APP_SECRET="你的 appSecret"

# 自签证书或 IP 直连场景可临时使用；生产环境建议配置 HIK_CA_CERT
export HIK_INSECURE=1
```

不要将 `appSecret`、Token 或包含真实个人信息的数据提交到 Git 仓库。

### 常用工具

设置脚本目录：

```bash
HIK_BASE="/path/to/skills/hikvision-integration/scripts"
```

#### 检查网络连通性

```bash
"$HIK_BASE/hik-api.sh" ping
```

用于检查 DNS、TCP 和 HTTPS 是否能够到达海康网关。

#### 签名调用只读接口

```bash
"$HIK_BASE/hik-api.sh" call \
  POST /artemis/api/resource/v1/org/orgList \
  '{"pageNo":1,"pageSize":1}'
```

成功判据是 HTTP 200 且响应体 `code="0"`。海康业务失败通常仍返回 HTTP 200，因此不能只看 HTTP 状态码。

#### 获取网关 Token

```bash
"$HIK_BASE/hik-api.sh" token
```

写接口需要 `access_token` 时，可使用该命令获取并配置 `HIK_ACCESS_TOKEN`。

#### 抓取真实回调

```bash
python3 "$HIK_BASE/hik-capture-sink.py" \
  --port 9099 \
  --out /tmp/hik-captures
```

将海康事件订阅地址临时指向该接收器，即可保存原始请求体和请求头，用于确认报文结构以及是否包含 `x-ca-*` 签名头。

> 抓取内容可能包含人脸地址、身份证号等敏感信息，仅供临时联调，完成后应删除捕获目录。

#### 派生 personId

```bash
HIK_PERSON_ID_NAMESPACE="your-system" \
  "$HIK_BASE/hik-person-id.sh" student 10001
```

输出 32 位确定性 UUID。服务端必须使用相同命名空间、类型、主键和代数规则，避免人员 ID 冲突。

### 参考文档

- [`hikvision-integration/SKILL.md`](hikvision-integration/SKILL.md)：完整执行流程。
- [`references/architecture.md`](hikvision-integration/references/architecture.md)：架构分层、回调、订阅、同步任务和图片处理。
- [`references/protocol.md`](hikvision-integration/references/protocol.md)：签名、SDK、Token、错误码和重试策略。
- [`references/payloads.md`](hikvision-integration/references/payloads.md)：回调报文与抓拍图结构。
- [`references/ops.md`](hikvision-integration/references/ops.md)：四层联调、上线清单和应急开关。
- [`references/pitfalls.md`](hikvision-integration/references/pitfalls.md)：已知问题清单。

---

## 第三方插件 Skill（仅文档）

以下三个项目推荐直接使用上游提供的安装方式。本仓库不复制其源码，也不建立自动同步；需要更新时请以上游仓库为准。

### Compound Engineering

- 上游仓库：<https://github.com/EveryInc/compound-engineering-plugin>
- 用途：提供 brainstorming、planning、implementation、code review、commit、debug、documentation 等工程闭环 Skill。
- 适用宿主：Claude Code、Codex、Cursor 等支持插件或 Skill 的 Agent。
- 使用方式：在宿主中添加上游插件市场并安装，或按照上游 README 将 `skills/` 接入对应 Agent。
- 常见 Skill：`ce-brainstorm`、`ce-plan`、`ce-work`、`ce-code-review`、`ce-commit`、`ce-debug`。

### ego-lite

- 上游仓库：<https://github.com/citrolabs/ego-lite>
- 用途：为 AI Agent 提供独立的浏览器工作空间，复用用户已登录的浏览器状态，同时避免抢占当前标签页。
- 安装 Skill：

```bash
npx skills add citrolabs/ego-lite
```

- 前置条件：Skill 需要配合 ego lite 桌面应用使用；应用支持 macOS 和 Windows。
- 使用示例：

```text
/ego-browser 打开指定页面，读取内容并生成摘要
```

### Hallmark

- 上游仓库：<https://github.com/nutlope/hallmark>
- 用途：面向 Claude Code、Codex、Cursor 和 OpenCode 的前端设计 Skill，包含主题、页面审计和反“AI 模板感”检查。
- 安装 Skill：

```bash
npx skills add nutlope/hallmark -g
```

- 前置条件：Node.js 18+；浏览器渲染检查还需要 Chrome 和 `puppeteer-core`。
- 使用示例：

```text
/hallmark 为我的产品设计一个落地页
/hallmark redesign ./src/app
/hallmark audit ./index.html
```

---

## MCP 工具（仅文档）

以下 MCP 工具用于扩展 Agent 的代码理解和逆向分析能力，本仓库不包含其实现或配置。

### CodeGraph MCP

- 用途：为代码仓库建立文件、符号、调用关系和依赖图，让 Agent 优先通过结构化查询理解代码，而不是反复使用 `grep` 和整文件读取。
- 典型能力：
  - 查询符号定义、调用者和被调用者。
  - 分析修改影响范围。
  - 探索任务相关代码和调用路径。
  - 在索引过期时提示重新读取源文件。
- 推荐工作流：
  1. 在项目根目录初始化索引：`codegraph init`。
  2. 优先调用 MCP 的 `codegraph_explore` 或等价工具。
  3. 需要调用关系时使用 `codegraph query`、`codegraph callers`、`codegraph callees`。
  4. 修改前使用 `codegraph impact` 评估影响。
  5. 图谱过期或提示失效时，再直接读取对应源文件。
- 注意：具体安装命令和 MCP 配置以所使用的 CodeGraph 发行版为准；`.codegraph/` 索引目录通常应作为本地缓存处理，不要提交到业务仓库。

### REA MCP

- 官方仓库：<https://github.com/morluto/rea>
- 用途：通过 MCP 和 CLI 分析二进制文件、JavaScript/Electron 应用、.NET 程序集、网站及运行时行为，并返回支持结论的证据。
- 安装：

```bash
npx rea-agents setup
```

- 前置条件：Node.js 22.19+、24.11+ 或 26+；原生二进制分析还需要 Hopper、Ghidra、IDA 等分析引擎。
- 使用边界：只分析自己拥有或获得明确授权的软件、数据和环境；不要用于绕过许可、窃取密钥或未授权访问。
- 更新：

```bash
npx rea-agents@latest setup
```

---

## 目录结构

```text
skills/
├── README.md
├── lanhu-monitor/
│   ├── SKILL.md
│   ├── lanhu_monitor.example.yaml
│   ├── references/
│   └── scripts/
├── wecom-key/
│   ├── SKILL.md
│   ├── references/
│   └── scripts/
└── hikvision-integration/
    ├── SKILL.md
    ├── assets/
    ├── references/
    └── scripts/
```

## 许可证与责任

本仓库中的脚本仅供学习以及在拥有合法权限的环境中本地使用。使用者应遵守相关服务条款和当地法律法规，并对账号、Cookie、密钥和本地数据的安全负责。
