# Skills

本仓库收录两个可独立使用的本地 Skill：

| Skill | 用途 | 运行环境 |
|---|---|---|
| [`lanhu-monitor`](#lanhu-monitor) | 监控蓝湖 Axure 原型版本变化，提取页面字段，与研发任务清单比对并生成变更报告 | Python 3.10+ |
| [`wecom-key`](#wecom-key) | 在 macOS 上解析企业微信本地数据库密钥并校验可用性，不导出聊天内容 | macOS、企业微信 5.x、Xcode Command Line Tools |

> 两个 Skill 都只在本地运行。使用前请确保你拥有相关账号和数据的访问权限；不要将 Cookie、密钥或数据库文件提交到 Git 仓库。

## 通用安装

```bash
git clone https://github.com/CarlJia/skills.git
cd skills
```

后文命令默认在当前仓库根目录执行。也可以把两个目录分别复制到 `~/.claude/skills/`，作为 Claude Skill 使用。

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

## 目录结构

```text
skills/
├── README.md
├── lanhu-monitor/
│   ├── SKILL.md
│   ├── lanhu_monitor.example.yaml
│   ├── references/
│   └── scripts/
└── wecom-key/
    ├── SKILL.md
    ├── references/
    └── scripts/
```

## 许可证与责任

本仓库中的脚本仅供学习以及在拥有合法权限的环境中本地使用。使用者应遵守相关服务条款和当地法律法规，并对账号、Cookie、密钥和本地数据的安全负责。
