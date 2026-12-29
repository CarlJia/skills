#!/usr/bin/env bash
# ==============================================================================
# 海康 personId 确定性派生（与服务端实现必须同一套算法）
#
# 为什么不直接用业务主键：不同业务实体（如学生 / 家长）在海康侧共用一张人员资源表，
# 直接用自增主键当 personId 会撞号；且删除人员是软删除（进回收站），personId 不释放，
# 被占用时只能「换代数」重新派生一个新的 32 位 UUID。
#
# 算法：
#   输入串 = "<系统前缀>:hik-person:<类型>:<主键>"
#            （代数 > 0 时末尾追加 ":g<代数>"，即 "…:<主键>:g1"）
#   摘要   = MD5(UTF-8 输入串)
#   改写   = byte6 = 0x30 | (byte6 & 0x0f)   → UUID 版本位 3
#            byte8 = 0x80 | (byte8 & 0x3f)   → UUID variant 位
#   输出   = 32 位十六进制（去掉短横线）
#
# 环境变量：
#   HIK_PERSON_ID_NAMESPACE  系统前缀（必填或使用默认值 app）
#
# 用法：hik-person-id.sh <类型> <主键> [代数]
#   HIK_PERSON_ID_NAMESPACE=tiji-pickup hik-person-id.sh student 1
#   → 0911df4f182e39698e67414edcdc9bc0
#
# ⚠️ 改服务端算法（NAMESPACE / 派生规则 / 是否去短横线 / 代数后缀）时必须同步改这里，
#    并更新服务端单测里钉死的期望值——那个用例是两侧算法不漂移的护栏。
# ==============================================================================

set -u

usage() {
  echo "用法：$(basename "$0") <类型> <主键> [代数]"
  echo "环境变量：HIK_PERSON_ID_NAMESPACE（系统前缀，默认 app）"
}

if [[ $# -lt 2 || "${1:-}" == "help" || "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 1
fi

type="$1"
id="$2"
gen="${3:-0}"
namespace="${HIK_PERSON_ID_NAMESPACE:-app}"

if [[ ! "$type" =~ ^[A-Za-z0-9_-]+$ ]]; then
  echo "错误：类型只能是字母/数字/下划线/短横线（当前：${type}）" >&2
  exit 1
fi
if [[ ! "$id" =~ ^[A-Za-z0-9_-]+$ ]]; then
  echo "错误：主键只能是字母/数字/下划线/短横线（当前：${id}）" >&2
  exit 1
fi
if [[ ! "$gen" =~ ^[0-9]+$ ]]; then
  echo "错误：代数必须是非负整数（当前：${gen}）" >&2
  exit 1
fi

name="${namespace}:hik-person:${type}:${id}"
if (( gen > 0 )); then
  name="${name}:g${gen}"
fi

if ! command -v openssl >/dev/null 2>&1; then
  echo "错误：缺少 openssl" >&2
  exit 1
fi

hex=$(printf '%s' "$name" \
      | openssl dgst -md5 -binary \
      | od -An -tx1 | tr -d ' \n')
if [[ ${#hex} -ne 32 ]]; then
  echo "错误：MD5 摘要异常：${hex}" >&2
  exit 1
fi

# UUID 版本位（byte6 高 4 位）→ 3
hex="${hex:0:12}3${hex:13}"
# UUID variant 位（byte8 高 2 位）→ 10，即 byte8 = 0x80 | (byte8 & 0x3f)
b8="${hex:16:1}"
case "$b8" in
  [048c]) b8="8${b8:1}" ;;
  [159d]) b8="9${b8:1}" ;;
  [26ae]) b8="a${b8:1}" ;;
  [37bf]) b8="b${b8:1}" ;;
esac
hex="${hex:0:16}${b8}${hex:17}"

printf '%s\n' "$hex"
