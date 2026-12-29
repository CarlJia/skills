#!/bin/bash
# ---------------------------------------------------------------------------
# capture_key.sh —— 从企业微信进程里「断点抓」wxSQLite3 的库密钥
#
# 原理（5.0.13 arm64 主二进制逆向确认）：
#   页级 codec 的调度函数在文件地址 0x100294840，调用约定是
#       x0 = codec ctx
#       x1 = 页号（1 起）
#       x2 = 0 解密 / 非 0 加密
#       x3 = 16 字节「原始密钥材料」的指针
#   函数内部把 16 字节原始密钥 + LE32(页号) + "sAlT" 拼成 24 字节做 MD5，
#   得到页密钥；IV 则是 MD5(4×LE32(LCG(页号+1)))。
#   所以在函数入口断住，一次就能同时拿到「原始密钥」和「页号」。
#
# 特点：
#   * 不导出内存快照（不落盘任何聊天页），只读 16 字节密钥材料；
#   * 密钥不打印到终端，只写进 0600 的本地文件；
#   * 需要 lldb（Xcode 命令行工具自带）。
#
# 用法：
#   ./capture_key.sh              # 默认抓 90 秒
#   ./capture_key.sh 180          # 抓 180 秒
# ---------------------------------------------------------------------------
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

CAP_SECONDS=90
CFG_DIR="$HOME/.config/wecom"
KEYS="$CFG_DIR/dbkey.json"
DB_ROOT="$HOME/Library/Containers/com.tencent.WeWorkMac/Data/Library/Application Support/WXWork/Data"

while [ $# -gt 0 ]; do
    case "$1" in
        --db-root) DB_ROOT="$2"; shift 2 ;;
        --out) KEYS="$2"; shift 2 ;;
        --seconds) CAP_SECONDS="$2"; shift 2 ;;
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
CAP="$TMPD/cap.json"
LOG="$TMPD/lldb.log"
# 抓到的候选留一份到 ~/.config/wecom/cap.json（0600），方便事后诊断
KEEP_CAP="$CFG_DIR/cap.json"
trap 'rm -rf "$TMPD"' EXIT

echo "[1/3] 附加 lldb 到企业微信 (pid=$PID)，抓取窗口 ${CAP_SECONDS}s"
echo "      抓取期间请在企微里点开任意一个聊天（让它读库 → 触发页密钥派生）"

lldb -p "$PID" -b \
     -o "command script import $HERE/wecom_keycap.py" \
     -o "keycap_setup $CAP" \
     -o "process continue" \
     -o "keycap_finish" \
     -o "process detach" \
     -o "quit" >"$LOG" 2>&1 &
LLDB_PID=$!

# 轮询：抓到东西并且不再增长就收工，否则等到窗口用完
WAITED=0
LAST_N=0
IDLE=0
while kill -0 "$LLDB_PID" 2>/dev/null && [ "$WAITED" -lt "$CAP_SECONDS" ]; do
    N=0
    if [ -f "$CAP" ]; then
        N="$(wc -l < "$CAP" | tr -d ' ')"
    fi
    N="${N:-0}"
    if [ "$N" -gt "$LAST_N" ]; then
        LAST_N="$N"
        IDLE=0
    else
        IDLE=$((IDLE + 1))
        # 已经有货、而且 8 秒没新增 → 够了，收工
        if [ "$N" -ge 1 ] && [ "$IDLE" -ge 8 ]; then
            break
        fi
    fi
    sleep 1
    WAITED=$((WAITED + 1))
done

# 收掉 lldb（它在 process continue 里等着），并确保企微不在暂停状态
kill "$LLDB_PID" 2>/dev/null || true
sleep 0.5
kill -CONT "$PID" 2>/dev/null || true
wait "$LLDB_PID" 2>/dev/null || true

grep -E '^\[keycap\]' "$LOG" 2>/dev/null | head -8 || true

if [ ! -s "$CAP" ]; then
    echo >&2
    echo "[!] 没抓到候选。" >&2
    echo "    试试：① 抓取窗口调大（./capture_key.sh --seconds 180）；" >&2
    echo "          ② 在企微里多翻几个聊天/收发一条消息，让它读库；" >&2
    echo "          ③ 确认企微版本（5.0.x arm64）。" >&2
    echo "    lldb 日志已随临时目录删除。" >&2
    exit 1
fi

cp "$CAP" "$KEEP_CAP"
chmod 600 "$KEEP_CAP"
echo "[1b] 候选留档：$KEEP_CAP"

echo "[2/3] 用抓到的候选反推各库密钥 ..."
python3 "$HERE/wecom_keyderive.py" \
        --captures "$CAP" --db-root "$DB_ROOT" --out "$KEYS"
rc=$?
chmod 600 "$KEYS" 2>/dev/null || true

if [ $rc -ne 0 ]; then
    echo >&2
    echo "[!] 没能从候选里推出密钥。" >&2
    exit 1
fi

echo "[3/3] 密钥已写入 ${KEYS}（权限 600，不打印内容）"
