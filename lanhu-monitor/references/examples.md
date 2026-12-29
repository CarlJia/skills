# lanhu-monitor 使用示例

## 场景 1：首次接入项目

```bash
# 1. 安装依赖（可选）
pip install pyyaml python-dotenv

# 2. 把示例配置复制到项目根目录
cp ~/.claude/skills/lanhu-monitor/lanhu_monitor.example.yaml \
   ~/your-project/lanhu_monitor.yaml

# 3. 编辑配置，填入 tid / pid / image_id / research_md

# 4. 设置蓝湖 Cookie
export LANHU_COOKIE='lanhuapp_session=xxx; aliyungf_tc=...; ...'

# 5. 检测当前版本
python ~/.claude/skills/lanhu-monitor/scripts/lanhu_diff.py detect \
    --config ~/your-project/lanhu_monitor.yaml

# 6. 提取字段（首次会下载 ~1000 个文件，耗时几分钟）
python ~/.claude/skills/lanhu-monitor/scripts/lanhu_diff.py extract \
    --config ~/your-project/lanhu_monitor.yaml

# 7. 比对差异
python ~/.claude/skills/lanhu-monitor/scripts/lanhu_diff.py diff \
    --config ~/your-project/lanhu_monitor.yaml

# 8. 把差异追加到研发任务清单
python ~/.claude/skills/lanhu-monitor/scripts/lanhu_diff.py sync \
    --config ~/your-project/lanhu_monitor.yaml
```

## 场景 2：每周一查看原型是否更新

```bash
# 一次性执行 detect + extract + diff + sync
python ~/.claude/skills/lanhu-monitor/scripts/lanhu_diff.py all \
    --config ~/your-project/lanhu_monitor.yaml

# 如果有更新，会自动追加到研发任务清单的「变更日志」章节
```

## 场景 3：仅检测，不下载

```bash
python ~/.claude/skills/lanhu-monitor/scripts/lanhu_diff.py detect \
    --config ~/your-project/lanhu_monitor.yaml
# 返回值：0=无变化，1=有新版本（适合作为 CI 触发条件）
```

## 场景 4：一次性把蓝湖原型 dump 成 md 文档（无需配置文件）

```bash
python ~/.claude/skills/lanhu-monitor/scripts/lanhu_diff.py dump \
    --url "https://lanhuapp.com/web/#/item/project/product?tid=143f9420...&pid=e8deebd0...&docId=2ca7caac..." \
    --output ./家长接送系统.md

# 可选：下载全部 CSS/JS/图片
python ~/.claude/skills/lanhu-monitor/scripts/lanhu_diff.py dump \
    --url "<URL>" \
    --output ./长阳智慧学校.md \
    --download-resources
```

会在 `./家长接送系统/` 下生成：
- `家长接送系统.md`（完整字段文档）
- `index.json`（Axure 页面索引）
- `*.html`、`*.js`、`*.mapping.json`（140 张页面）

**使用场景：**
- 一次性备份原型（防止被删除）
- 给非蓝湖账号的同事查看
- 作为 PR / 设计评审的基线
- 与历史版本做对比

## 场景 5：在 GitHub Actions 中定时执行

`.github/workflows/lanhu-monitor.yml`:

```yaml
name: lanhu-monitor
on:
  schedule:
    - cron: '0 9 * * 1'   # 每周一上午 9 点
  workflow_dispatch:

jobs:
  sync:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.12'
      - run: pip install pyyaml python-dotenv
      - name: Run lanhu_diff
        env:
          LANHU_COOKIE: ${{ secrets.LANHU_COOKIE }}
        run: |
          cp ~/.claude/skills/lanhu-monitor/lanhu_monitor.example.yaml ./lanhu_monitor.yaml
          # 注意：实际请把完整配置放在仓库里，secrets 仅注入 cookie
          python ~/.claude/skills/lanhu-monitor/scripts/lanhu_diff.py all \
              --config ./lanhu_monitor.yaml
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: lanhu-diff-report
          path: lanhu_diff_output/
      - uses: stefanzweifel/git-auto-commit-action@v5
        if: success()
        with:
          commit_message: "chore: 同步蓝湖原型变更（auto）"
```

## 输出物

| 文件 | 内容 |
|---|---|
| `lanhu_diff_output/full/` | 完整 Axure 资源（HTML/CSS/JS/图片），可启动 `python3 -m http.server` 浏览器预览 |
| `lanhu_diff_output/extracted.json` | 结构化字段提取（页面名 → 字段数组） |
| `lanhu_diff_output/core_pages_text.md` | 核心页面文字（人类可读） |
| `lanhu_diff_output/diff_report.json` | 结构化差异报告 |
| `lanhu_diff_output/diff_report.md` | 人类可读差异报告 |
| `.lanhu_state.json` | 上次同步的版本号 |

## 典型场景示例

### 案例 A：发现大屏简化（2026-09-24）

原型页面「大屏」批注：

```
只保留视频监控和报警
全部拿掉，默认一个大屏
两侧信息移除
风险提示移除
报警中心：只包含AI报警和现场管理报警
```

脚本输出：

```
diff 完成：6 批注 / 24 新增 / 0 删除
```

研发任务清单自动追加：

```
| 2026-09-24 | auto-sync | 蓝湖原型自动同步
# 蓝湖原型变更报告
...
## 产品批注（重要）
- 只保留视频监控和报警
- 全部拿掉，默认一个大屏
...
```

### 案例 B：检测到新版本但无需同步

`detect` 返回 1（有新版本），但 `extract` → `diff` 后产品方评估"暂不变更"，手动跳过 `sync`。下次 CI 仍会重新检测。