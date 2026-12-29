# 企微密钥解析排障

## 前置环境

| 现象 | 处理 |
|---|---|
| 找不到企业微信进程 | 启动并登录企业微信；确认进程名为「企业微信」 |
| 没有 `lldb` | 安装 Xcode Command Line Tools：`xcode-select --install` |
| 找不到数据目录 | 确认已在本机登录过企业微信；检查 `~/Library/Containers/com.tencent.WeWorkMac/Data/Library/Application Support/WXWork/Data` |

## 抓取阶段

| 现象 | 处理 |
|---|---|
| `capture_key.sh` 没抓到候选 | 窗口内实际在企业微信里点开任意一个聊天；调大窗口 `--seconds 180`；或改用 `scan_key.sh` |
| 断点自检失败（指令不等于预期） | 企微版本/架构与逆向地址不匹配，先确认企微版本是否为 5.0.x arm64；改用 `scan_key.sh` 从内存结构体扫描 |
| 扫描期间企微卡住 | 内存扫描会暂停进程，扫描完成后自动恢复；不要强杀 lldb |

## 推导与校验阶段

| 现象 | 处理 |
|---|---|
| `check_keys.py` 显示某账号「候选都不匹配」 | 该账号密钥未抓到；每个账号一把密钥，需切换到该账号后重新 `capture_key.sh --seconds 180`（抓取时点开该账号的聊天） |
| `wecom_keyderive.py` 全部 `✗`，且提示「连页 1 首块都没解出来」 | 候选密钥本身不对（先重抓）；若刚改过 `decrypt_db.py`，核对 `CCCrypt` 的 `op` 必须为 `1` |
| 「首块对上了但整页校验不过」 | 页号或页布局假设未命中，检查企微版本变化 |
| dbkey.json 只有 `_format` / `_db_dir` | 尚无按库条目；以 `check_keys.py` 的候选校验结果为准，并重新跑推导 |

## lldb / 抓取脚本踩坑记录

- attach 场景下 `SBBreakpoint.SetScriptCallbackFunction` 不触发，改用 `SetCommandLineCommands`（需 `SBStringList` + `AppendString`）。
- 断点命令里取帧用 `process.GetSelectedThread().GetFrameAtIndex(0)`，不要用 `target.GetFrameAtIndex(0)`。
- 断点命令列表里的 `continue` 必须单独一条。
- 主二进制是 fat 二进制：用模块头地址换算 `hdr + (file_addr - 0x100000000)`，下断点前先读运行地址 4 字节与文件首指令比对（`wecom_keycap.py` 已做自检）。
- 反汇编 `--start-address` 对 fat 二进制无效：先 `lipo -thin arm64` 抽出切片。

## 安全提醒

- 密钥文件等价于解密凭据：权限 600、目录 700，别提交进仓库、别外传。
- 本流程不落盘内存快照、不输出聊天明文；向用户汇报时只报账号/库名与 ✓/✗。
