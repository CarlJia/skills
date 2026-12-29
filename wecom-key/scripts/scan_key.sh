#!/bin/bash
# ---------------------------------------------------------------------------
# scan_key.sh —— 在企业微信进程内存里扫 wxSQLite3 的 codec 结构体，取出密钥
#
# 抓不到断点时的备选方案：不依赖「应用恰好在跑某个函数」，
# 而是直接按结构体特征在堆里找：
#
#   codec 描述符：[u64 key_len][u32 mode=2][u64 slot][原始密钥 32B]
#   cipher ctx  ：[u8 flag=1][u32 counter][16B AES 密钥][…]
#
# 扫描在 lldb 进程内完成，**不导出内存快照**（不落盘任何聊天页）。
# 找到的候选写进 0600 的本地文件，再由 wecom_keyderive.py 用真实库交叉验证。
#
# 注意：扫描期间企业微信会被暂停（lldb 附加后进程处于 stop 状态），几分钟后自动恢复。
#
# 用法：
#   ./scan_key.sh                 # 默认
#   ./scan_key.sh --out ~/.config/wecom/dbkey.json
# ---------------------------------------------------------------------------
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

CFG_DIR="$HOME/.config/wecom"
KEYS="$CFG_DIR/dbkey.json"
DB_ROOT="$HOME/Library/Containers/com.tencent.WeWorkMac/Data/Library/Application Support/WXWork/Data"

while [ $# -gt 0 ]; do
    case "$1" in
        --db-root) DB_ROOT="$2"; shift 2 ;;
        --out) KEYS="$2"; shift 2 ;;
        --pid) WECHAT_PID="$2"; shift 2 ;;
        *) shift ;;
    esac
done

mkdir -p "$CFG_DIR"; chmod 700 "$CFG_DIR"

PID="${WECHAT_PID:-}"
if [ -z "$PID" ]; then
    PID="$(pgrep -x '企业微信' | head -n 1 || true)"
fi
if [ -z "$PID" ]; then
    PID="$(pgrep -f '企业微信.app/Contents/MacOS' | head -n 1 || true)"
fi
if [ -z "$PID" ]; then
    echo "找不到企业微信进程，请先启动并登录企业微信。" >&2
    exit 1
fi

TMPD="$(mktemp -d)"
chmod 700 "$TMPD"
CAND="$TMPD/cands.json"
LOG="$TMPD/lldb.log"
trap 'rm -rf "$TMPD"' EXIT

echo "[1/3] 附加 lldb 到企业微信 (pid=$PID)，扫描 codec 结构体…"
echo "      期间企微会短暂暂停，扫完自动恢复。"

lldb -p "$PID" -b \
     -o "command script import $HERE/wecom_descscan.py" \
     -o "descscan $CAND" \
     -o "process detach" \
     -o "quit" >"$LOG" 2>&1
rc=$?

grep -E '^\[descscan\]' "$LOG" 2>/dev/null | head -20 || true

if [ ! -s "$CAND" ]; then
    echo >&2
    echo "[!] 没扫到候选结构体。" >&2
    exit 1
fi

echo "[2/3] 用候选反推各库密钥 ..."
python3 "$HERE/wecom_keyderive.py" \
        --captures "$CAND" --db-root "$DB_ROOT" --out "$KEYS"
rc=$?
chmod 600 "$KEYS" 2>/dev/null || true

if [ $rc -ne 0 ]; then
    echo >&2
    echo "[!] 没能从候选里推出密钥。" >&2
    exit 1
fi

echo "[3/3] 密钥已写入 ${KEYS}（权限 600，不打印内容）"
