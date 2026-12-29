---
name: lanhu-monitor
description: 监控蓝湖 Axure 原型版本变化、提取字段级文字、与本地研发任务清单比对差异并生成变更报告。适用于家长接送系统及类似以蓝湖为唯一设计源的项目。触发场景：用户要求「检测蓝湖原型更新」「提取原型字段」「比对原型与需求差异」「同步设计变更到研发任务清单」。
---

# 蓝湖原型监控与差异比对

将「蓝湖 Axure 原型拉取 → 字段提取 → 与研发任务清单比对 → 生成变更报告并同步到文档」封装为一键工作流。

## 使用前提

- Python 3.10+
- 环境变量 `LANHU_COOKIE`（蓝湖登录 Cookie，从浏览器 DevTools 抓取，参考 setup 章节）
- 项目根目录有一份 Markdown 格式的研发任务清单（章节结构支持扩展）
- 依赖：`pip install pyyaml`（如需解析 yaml 配置；脚本主体只依赖标准库）

## 配置文件

在工作目录下创建 `lanhu_monitor.yaml`：

```yaml
project:
  tid: "143f9420-5003-46de-9389-bf96896956c2"
  pid: "e8deebd0-0be4-40c5-9444-0657f26ffc99"

# 目标 Axure 文档（可监控多个）
targets:
  - name: "家长接送系统"
    image_id: "2ca7caac-338b-48fc-87be-433fdf47ef63"
    core_pages:
      - "学生信息管理"
      - "家长信息管理"
      - "在校人数统计"
      - "进出记录查询"
      - "大屏"
      - "异常接送管理"
      # ... 列出所有需要字段提取的核心页面

# 研发任务清单路径（相对配置文件）
research_md: "./研发任务清单-家长接送系统.md"

# 上次记录的版本号（脚本会自动更新）
state_file: ".lanhu_state.json"

# 输出目录
output_dir: "./lanhu_diff_output"
```

## 子命令

### 1. detect — 检测原型是否有新版本

```bash
python scripts/lanhu_diff.py detect
```

输出示例：

```
[家长接送系统]
  当前版本: 7fb19c7f-4e11-447d-aa6a-144d080e2f9e  (2026-09-23 13:39)
  本地记录: 7fb19c7f-4e11-447d-aa6a-144d080e2f9e
  状态: 无变化
```

如有更新会提示：

```
  状态: 新版本! 7fb19c7f... -> 8ac2...
  新版本时间: 2026-09-25 10:12
```

### 2. extract — 下载 + 提取字段文字

```bash
python scripts/lanhu_diff.py extract
```

行为：
- 下载 index.json（140 张页面列表）
- 读取 mapping.json 找到所有资源 URL
- 下载 HTML / data.js / styles.css / document.js / 图片到 `output_dir/full/`
- 用 HTML 实体解码 + 正则提取所有 `<div id="uX_text">` 文字
- 额外提取 placeholder / alt / 注释 / 数据属性
- 输出 `output_dir/extracted.json`（结构：页面名 → 字段列表）
- 输出 `output_dir/core_pages_text.md`（人类可读的核心页文字）

### 3. diff — 与研发任务清单比对

```bash
python scripts/lanhu_diff.py diff
```

行为：
- 加载 `extracted.json`
- 加载 `research_md`
- 比对：
  - **新增字段**（原型有，MD 没有）
  - **删除字段**（MD 有，原型没有）
  - **修改字段**（文案差异）
  - **批注**（产品方在原型上的明确指示）
- 输出 `output_dir/diff_report.json`（结构化差异）
- 输出 `output_dir/diff_report.md`（人类可读）

### 4. sync — 同步差异到研发任务清单

```bash
python scripts/lanhu_diff.py sync
```

行为：
- 把 `diff_report.md` 内容追加到 `research_md` 的「变更日志」章节
- 更新 `state_file` 记录新版本号

### 5. all — 一键完整流程

```bash
python scripts/lanhu_diff.py all
```

行为：依次执行 detect → extract → diff → sync。

### 6. dump — 根据 URL 拉取全部页面生成 md 文档

```bash
python scripts/lanhu_diff.py dump \
    --url "https://lanhuapp.com/web/#/item/project/product?tid=xxx&pid=xxx&docId=xxx" \
    --output ./家长接送系统.md
```

可选参数：

- `--download-resources` 额外下载 CSS/JS/图片资源（默认仅下载 HTML/JS/mapping）
- `--output, -o` 输出 md 文件路径（同名子目录存放 HTML/JS 资源）

行为：
- 自动从 URL 解析 `tid / pid / docId / versionId`
- 调用蓝湖 API 拉取文档元数据与最新版本
- 下载 `index.json`（含所有页面）
- 下载所有页面的 HTML / data.js / mapping（140+ 文件）
- 提取所有页面文字（含 Master 导航结构）
- 生成完整 md 文档（带目录 + 每页一节）

**输出示例（节选）：**

```markdown
# 蓝湖原型完整文档

> 来源 URL：https://lanhuapp.com/web/#/item/project/product?...
> image_id：2ca7caac-338b-48fc-87be-433fdf47ef63
> 版本：7fb19c7f-4e11-447d-aa6a-144d080e2f9e（Wed, 23 Sep 2026 13:39:08 UTC）
> 提取时间：2026-09-26T10:30:00
> 页面总数：140

## Master 导航结构

| ID | 名称 | 页面 |
|---|---|---|
| x9dqqt | 需求、信息、流程 | 需求、信息、流程.html |
| a2ew7i | 首页工作台 | 首页工作台.html |
| ... | ... | ... |

## 目录

- [首页工作台](#首页工作台)
- [学生信息管理](#学生信息管理)
- [家长信息管理](#家长信息管理)
- ...

---

## 首页工作台

<a id="首页工作台"></a>

- 家长接送系统
- 系统管理
- ...

## 学生信息管理

<a id="学生信息管理"></a>

- 学号
- 姓名
- 身份证号码
- ...
```

**适用场景：**

- 一次性备份原型（防止原型被删除/归档）
- 把原型内容给非蓝湖账号的人查看（如客户、合作方）
- 用作 PR 评审、设计走查的基线
- 与历史版本做 diff（dump 同一 URL 的两个 versionId，diff 两次的 md）

## 工作流（手动步骤）

```bash
# 首次使用
cp ~/.claude/skills/lanhu-monitor/lanhu_monitor.yaml ~/your-project/
cd ~/your-project
export LANHU_COOKIE='...'   # 从浏览器 DevTools 抓取
python ~/.claude/skills/lanhu-monitor/scripts/lanhu_diff.py detect
python ~/.claude/skills/lanhu-monitor/scripts/lanhu_diff.py extract
python ~/.claude/skills/lanhu-monitor/scripts/lanhu_diff.py diff
python ~/.claude/skills/lanhu-monitor/scripts/lanhu_diff.py sync
```

## 自动化建议

可在 CI（如 GitHub Actions / GitLab CI）中按 cron 调度；将 `LANHU_COOKIE` 存为仓库 Secret；任务触发时调用 `lanhu_diff.py all`，把 `lanhu_diff_output/` 上传为构建产物。

## 输出示例

### `diff_report.md` 节选

```markdown
# 家长接送系统 原型变更报告

版本: 7fb19c7f -> 8ac2...  时间: 2026-09-25 10:12

## 重大变更（产品方批注）

| 页面 | 批注 |
|---|---|
| 大屏 | 「只保留视频监控和报警」 |
| 大屏 | 「全部拿掉，默认一个大屏」 |
| AI 报警设置 | 「去除」 |
| 首页工作台 | 「去除待办/通知」 |

## 新增字段（5）

| 页面 | 字段 |
|---|---|
| 异常接送管理 | 家长电话 |
| 异常接送管理 | 家长照片 |
| ... | ... |

## 删除字段（2）

| 页面 | 字段 |
|---|---|
| 大屏 | 学生滚动流（移除） |
| AI 报警设置页 | 整页删除 |
```

## 关键技术细节

### OSS 文件命名规则

Axure 文件存放在阿里云 OSS：

```
https://lanhu-axure-file.oss-cn-beijing.aliyuncs.com/<sign_md5>
```

- HTML / JS 文件命名: `<PID>_md5__<hash>.<ext>` （如 `e8deebd0-..._md5__abc123.html`）
- CSS / 图片命名: `md5__<hash>.<ext>`
- mapping 文件命名: `md5__<hash>.json`

### HTML 文字提取

Axure 文字通过 `<div id="u{N}_text" class="text "><p><span>&#x5BB6;&#x957F;</span></p></div>` 模式存储，需用 `html.unescape()` 解码。

### 蓝湖 API

- 项目图片列表: `GET /api/project/images?project_id={pid}&team_id={tid}`
- 单图详情（含版本）: `GET /api/project/image?image_id={id}&team_id={tid}&project_id={pid}&dds_status=1`
- Axure JSON 索引（在 versions[].json_url 中）

## 已知局限

1. **图片字段**无法直接解析（CSS 背景图，文字在 PNG 内）
2. **动态渲染内容**（如 repeater 重复项）需要逐条在 extracted.json 中查找
3. **原型嵌套页面**（如 popup / master 子组件）需要额外的页面 ID
4. **字段映射**需人工维护（产品方常用语 vs 研发用语）

## 参考案例

- 家长接送系统 V1.0 → V1.1 → V1.2 三版变更日志（项目 `/Users/leo/Documents/my-project/研发任务清单-家长接送系统.md`）

## Cookie 获取方式（不写入仓库）

1. 浏览器打开 `lanhuapp.com` 并登录
2. F12 → Network 面板 → 任意 XHR 请求
3. 复制 Request Headers 中 `Cookie` 字段的整串值（从 `lanhuapp_session=xxx` 开始）
4. 在 shell 中 `export LANHU_COOKIE='<整串值>'`
5. 在 CI 中使用 Secret 存储

---

**生成日期**：2026-09-25
**版本**：1.0