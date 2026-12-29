---
name: wecom-key
description: 从运行中的 macOS 企业微信（WeCom 5.x）提取并解析本地数据库解密密钥（wxSQLite3 页级 AES-128-CBC），校验各账号密钥可用性并写入本机 0600 文件。用户提到「解析企微密钥」「抓/提取企业微信数据库密钥」「获取企微 key」「验证/匹配企微密钥」「企微密钥解不开」时使用。只处理密钥，不导出聊天内容。
---

# 企业微信密钥解析

把「企微进程抓候选 → 反推各库密钥 → 校验可解密性 → 落盘 0600」封装为可重复执行的流程。**密钥字节全程只在内存和本机 0600 文件里，禁止打印到终端、对话或日志。**

脚本目录：`BASE="$HOME/.claude/skills/wecom-key/scripts"`

## 前置检查

```bash
BASE="$HOME/.claude/skills/wecom-key/scripts"
DATA_ROOT="$HOME/Library/Containers/com.tencent.WeWorkMac/Data/Library/Application Support/WXWork/Data"

pgrep -x '企业微信' >/dev/null || echo "[缺] 企业微信未运行"
command -v lldb >/dev/null || echo "[缺] lldb（需 Xcode 命令行工具）"
[ -d "$DATA_ROOT" ] || echo "[缺] 企微数据目录不存在"
```

完成判据：三项均无 `[缺]` 输出。任一项缺失先按 `references/troubleshooting.md` 处理，处理不了就停止。

## 主流程：解析企微密钥

1. **告知配合动作**：抓取窗口内需要在企业微信里点开任意一个聊天（触发读库 → 页密钥派生）。
   完成判据：已告知用户并确认企微处于已登录状态。
2. **抓取候选密钥**（断点方案，默认 90 秒窗口）：
   ```bash
   "$BASE/capture_key.sh" --seconds 90
   ```
   若断点抓不到候选，退回内存结构扫描（企微会短暂暂停，数秒后恢复）：
   ```bash
   "$BASE/scan_key.sh"
   ```
   完成判据：命令退出码为 0，`~/.config/wecom/cap.json` 存在且非空。
3. **反推各库密钥**：`capture_key.sh` / `scan_key.sh` 已自动调用 `scripts/wecom_keyderive.py`，生成 `~/.config/wecom/dbkey.json`（权限 600）。需要单独重跑时：
   ```bash
   python3 "$BASE/wecom_keyderive.py" \
     --captures "$HOME/.config/wecom/cap.json" \
     --db-root "$DATA_ROOT" \
     --out "$HOME/.config/wecom/dbkey.json"
   ```
   完成判据：输出至少一个库 `✓`，退出码 0。
4. **校验密钥可用性**：
   ```bash
   python3 "$BASE/check_keys.py"
   ```
   只输出每个账号是否可解开及候选序号，不打印密钥。
   完成判据：退出码 0 且至少一个账号 `✓`。

## 分支：只校验已有密钥

已有 `cap.json` / `dbkey.json`、无需重新抓取时，只执行第 4 步校验：

```bash
python3 "$BASE/check_keys.py" [--account <账号ID>]
```

完成判据：输出明确的可用账号清单；退出码 0 表示至少一个账号可用，1 表示全部失败。

## 分支：密钥对不上或需要重新抓取

- 每个账号一把密钥：换账号重抓，抓取时在该账号下点开聊天：
  ```bash
  "$BASE/capture_key.sh" --seconds 180
  ```
- 抓不到候选、lldb 报错、版本/地址不匹配等：见 `references/troubleshooting.md`。
- 加密格式、KDF/IV 与页布局细节：见 `references/algorithm.md`。

## 脚本清单

| 文件 | 用途 |
|---|---|
| `scripts/capture_key.sh` | lldb 断点抓候选（主方案），自动调用推导脚本 |
| `scripts/scan_key.sh` | lldb 内存结构扫描（备选方案） |
| `scripts/wecom_keycap.py` | 断点抓取脚本（在 lldb 内运行） |
| `scripts/wecom_descscan.py` | 内存扫描脚本（在 lldb 内运行） |
| `scripts/wecom_keyderive.py` | 候选 → 每库密钥参数，写 `dbkey.json`（0600） |
| `scripts/wecomdb.py` | 算法与 `probe_db()` 页 1/2 校验 |
| `scripts/decrypt_db.py` | wxSQLite3 解密核心与 `verify_key()` |
| `scripts/check_keys.py` | 校验候选/按库密钥，输出账号可用性（不打印密钥） |
| `scripts/selftest_wxsqlite3.py` | 合成加解密自检 |
| `scripts/selftest_derive.py` | 合成推导链路自检 |

## 约束与安全

- 禁止 `cat` / `echo` / 日志打印 `cap.json`、`dbkey.json` 或任何 16 字节密钥材料。
- 不导出内存快照，不写聊天明文，不向任何外部服务发送密钥或密钥文件。
- 密钥文件权限必须为 600，`~/.config/wecom` 目录权限 700；不要提交到仓库。
- 后续解密/周报由工作区的 `export_plain.sh` 或 `wecom_weekly_report.py` 读取 `cap.json` 完成，不在此 skill 范围内。

## 验证清单

- [ ] `capture_key.sh` / `scan_key.sh` 退出码 0，`cap.json` 非空
- [ ] `wecom_keyderive.py` 至少一个库 `✓`（或只需校验旧密钥时跳过）
- [ ] `python3 "$BASE/check_keys.py"` 退出码 0 且至少一个账号 `✓`
- [ ] 全程终端输出未出现任何密钥 hex
- [ ] 可选：`python3 "$BASE/selftest_wxsqlite3.py"` 与 `python3 "$BASE/selftest_derive.py"` 通过
