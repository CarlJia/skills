#!/usr/bin/env bash
# ==============================================================================
# 海康 Artemis OpenAPI 直连工具（跨项目复用）
#
# 用于 L1–L3 分层排障：ping（网络）/ call（签名 + 路径契约）/ token（写接口 token）。
# 只依赖 curl + openssl；JSON 解析优先用 jq，其次 python3，最后退化为 sed。
#
# 用法：
#   hik-api.sh ping
#       检查 DNS / TCP / HTTPS 是否能到达 HIK_BASE_URL
#   hik-api.sh call METHOD PATH [BODY] [QUERY]
#       带 Artemis 签名调用海康接口。BODY 传 '@文件路径' 可从文件读取（大报文/人脸 base64）
#       例：hik-api.sh call POST /artemis/api/resource/v1/org/orgList '{"pageNo":1,"pageSize":1}'
#   hik-api.sh token [--export]
#       换取网关 access_token（POST /api/v1/oauth/token），供写接口的 access_token 头使用
#   hik-api.sh sign METHOD PATH [BODY] [QUERY]
#       仅打印签名（排查用）
#
# 环境变量：
#   HIK_BASE_URL       海康网关地址（如 https://isc.example.com，不带结尾 /）
#   HIK_APP_KEY        合作方 key
#   HIK_APP_SECRET     合作方 secret
#   HIK_ACCESS_TOKEN   可选，写接口用的 access_token 头
#   HIK_INSECURE       默认 1（curl -k，适配海康自签证书 + IP 直连）；设 0 严格校验
#   HIK_CA_CERT        指定 CA 证书路径（优先于 HIK_INSECURE）
#   HIK_TIMEOUT        默认 15 秒
#   HIK_OAUTH_TOKEN_PATH  默认 /api/v1/oauth/token（注意没有 /artemis 前缀）
#   HIK_SIGN_DEBUG=1   打印我方计算的 StringToSign（与海康 0x02401003 回显逐行对比）
#
# 输出约定：
#   响应体打到 stdout；日志与判读提示打到 stderr —— 可以 `... | jq .` 管道处理。
#   成功（HTTP 200 且 body.code="0"）退出码 0，否则退出码 1。
# ==============================================================================

set -u

log_info() { printf '[hik-api] %s\n' "$*" >&2; }
log_ok()   { printf '[hik-api] OK: %s\n' "$*" >&2; }
log_warn() { printf '[hik-api] WARN: %s\n' "$*" >&2; }
log_err()  { printf '[hik-api] ERROR: %s\n' "$*" >&2; }

require_cmd() {
  local c
  for c in "$@"; do
    command -v "$c" >/dev/null 2>&1 || { log_err "缺少命令：$c"; return 1; }
  done
}

require_env() {
  local v missing=0
  for v in "$@"; do
    if [[ -z "${!v:-}" ]]; then
      log_err "缺少环境变量：$v"
      missing=1
    fi
  done
  return $missing
}

# ---- 基础工具 ----
_hik_ts_ms() { echo $(( $(date +%s) * 1000 )); }

_hik_date_gmt() { LC_ALL=C date -u +"%a, %d %b %Y %H:%M:%S GMT"; }

_hik_content_md5() { printf '%s' "${1:-}" | openssl dgst -md5 -binary | openssl base64; }

_hik_hmac_b64() { printf '%s' "$2" | openssl dgst -sha256 -hmac "$1" -binary | openssl base64; }

# Headers 段：key 小写、LC_ALL=C 字典序、每段末尾带换行
_hik_headers() {
  [[ $# -lt 2 ]] && return 0
  local -a pairs=()
  while (( $# >= 2 )); do
    pairs+=("$(printf '%s' "$1" | tr 'A-Z' 'a-z'):$2")
    shift 2
  done
  local IFS=$'\n'
  printf '%s' "${pairs[*]}" | LC_ALL=C sort | paste -sd '\n' -
}

_hik_signed_url() {
  local path="$1" query="${2:-}"
  [[ -z "$query" ]] && { printf '%s' "$path"; return 0; }
  local sorted
  sorted=$(printf '%s' "$query" | tr '&' '\n' | LC_ALL=C sort | paste -sd '&' -)
  printf '%s?%s' "$path" "$sorted"
}

# 计算外呼签名：
#   _hik_sign METHOD PATH BODY QUERY TIMESTAMP NONCE DATE
_hik_sign() {
  local method="$1" path="$2" body="${3:-}" query="${4:-}" ts="$5" nonce="$6" date_hdr="$7"

  local accept="application/json;charset=UTF-8"
  local content_type="application/json;charset=UTF-8"
  local content_md5=""
  # ⚠️ 空 body 不发 Content-MD5，StringToSign 里也没有这一段
  [[ -n "$body" ]] && content_md5=$(_hik_content_md5 "$body")

  local headers_seg url_seg
  headers_seg="$(_hik_headers \
      x-ca-key "$HIK_APP_KEY" \
      x-ca-nonce "$nonce" \
      x-ca-timestamp "$ts")"$'\n'
  url_seg=$(_hik_signed_url "$path" "$query")

  local string_to_sign
  string_to_sign="$(printf '%s' "$method" | tr 'a-z' 'A-Z')"$'\n'
  [[ -n "$accept"       ]] && string_to_sign+="$accept"$'\n'
  [[ -n "$content_md5"  ]] && string_to_sign+="$content_md5"$'\n'
  [[ -n "$content_type" ]] && string_to_sign+="$content_type"$'\n'
  [[ -n "$date_hdr"     ]] && string_to_sign+="$date_hdr"$'\n'
  string_to_sign+="$headers_seg$url_seg"

  if [[ "${HIK_SIGN_DEBUG:-0}" == "1" ]]; then
    {
      echo "--- StringToSign ---"
      printf '%s\n' "$string_to_sign" | sed 's/^/  | /'
      echo "--------------------"
    } >&2
  fi

  _hik_hmac_b64 "$HIK_APP_SECRET" "$string_to_sign"
}

_json_get() {
  local json="$1" path="$2"
  if command -v jq >/dev/null 2>&1; then
    printf '%s' "$json" | jq -r --arg p "$path" 'getpath($p | split(".")) // empty' 2>/dev/null
    return 0
  fi
  if command -v python3 >/dev/null 2>&1; then
    printf '%s' "$json" | python3 -c 'import sys,json
try:
    d = json.load(sys.stdin)
    for k in sys.argv[1].split("."):
        d = d.get(k) if isinstance(d, dict) else None
    print("" if d is None else d)
except Exception:
    pass' "$path"
    return 0
  fi
  # 退化：只支持顶层字段
  printf '%s' "$json" | sed -n "s/.*\"${path##*.}\"[[:space:]]*:[[:space:]]*\"\{0,1\}\([^\",}]*\)\"\{0,1\}.*/\1/p" | head -1
}

_hik_tls_args() {
  if [[ -n "${HIK_CA_CERT:-}" ]]; then
    printf '%s\n' --cacert "$HIK_CA_CERT"
  elif [[ "${HIK_INSECURE:-1}" == "1" ]]; then
    printf '%s\n' -k
  fi
}

# 发一次带签名的请求，结果写入全局变量 RESP_HTTP / RESP_BODY
# _hik_http METHOD PATH BODY QUERY [NO_TOKEN=1]
_hik_http() {
  local method="$1" path="$2" body="${3:-}" query="${4:-}" no_token="${5:-0}"

  if [[ "$body" == @* ]]; then
    local bf="${body#@}"
    [[ -f "$bf" ]] || { log_err "BODY 文件不存在：$bf"; return 1; }
    body=$(cat "$bf")
  fi

  local ts nonce date_hdr sig
  ts=$(_hik_ts_ms)
  nonce=$(openssl rand -hex 8)
  date_hdr=$(_hik_date_gmt)
  sig=$(_hik_sign "$method" "$path" "$body" "$query" "$ts" "$nonce" "$date_hdr")

  local url="${HIK_BASE_URL%/}${path}"
  [[ -n "$query" ]] && url="${url}?${query}"

  local -a tls_args=()
  if [[ -n "${HIK_CA_CERT:-}" ]]; then
    tls_args=(--cacert "$HIK_CA_CERT")
  elif [[ "${HIK_INSECURE:-1}" == "1" ]]; then
    tls_args=(-k)
  fi

  local -a headers=(
    -H "Accept: application/json;charset=UTF-8"
    -H "Content-Type: application/json;charset=UTF-8"
  )
  [[ -n "$body" ]] && headers+=(-H "Content-MD5: $(_hik_content_md5 "$body")")
  headers+=(
    -H "Date: ${date_hdr}"
    -H "x-ca-key: ${HIK_APP_KEY}"
    -H "x-ca-timestamp: ${ts}"
    -H "x-ca-nonce: ${nonce}"
    -H "x-ca-signature: ${sig}"
    -H "x-ca-signature-headers: x-ca-key,x-ca-nonce,x-ca-timestamp"
  )
  if [[ "$no_token" != "1" && -n "${HIK_ACCESS_TOKEN:-}" ]]; then
    headers+=(-H "access_token: ${HIK_ACCESS_TOKEN}")
  fi

  local tmp_body=""
  local -a curl_args=(-sS "${tls_args[@]}" --max-time "${HIK_TIMEOUT:-15}"
                      -w '\n__HIK_HTTP__%{http_code}' -X "$(printf '%s' "$method" | tr 'a-z' 'A-Z')" "${headers[@]}")
  if [[ -n "$body" ]]; then
    tmp_body=$(mktemp "${TMPDIR:-/tmp}/hik-body.XXXXXX") || { log_err "创建临时 body 文件失败"; return 1; }
    (umask 077; printf '%s' "$body" > "$tmp_body")
    curl_args+=(--data-binary "@${tmp_body}")
  fi
  curl_args+=("$url")

  log_info "→ ${method} ${url} (ts=${ts} nonce=${nonce} sig=${sig:0:24}...)"
  local raw
  raw=$(curl "${curl_args[@]}" 2>&1) || true
  [[ -n "$tmp_body" ]] && rm -f "$tmp_body"

  RESP_HTTP="${raw##*__HIK_HTTP__}"
  RESP_BODY="${raw%$'\n'__HIK_HTTP__*}"
  [[ -z "$RESP_HTTP" ]] && RESP_HTTP="000"
  return 0
}

_hik_explain_code() {
  local code="$1" msg="${2:-}"
  local msg_lc
  msg_lc=$(printf '%s' "$msg" | tr '[:upper:]' '[:lower:]')
  if [[ "$msg_lc" == *token* ]]; then
    log_warn "疑似 token 问题（msg 含 token）：写接口需要 access_token 头，先跑 'hik-api.sh token --export'"
    return 0
  fi
  case "$code" in
    0x02401000|0x02401001) log_warn "APPKey 为空 / 合作方不存在 → 核对 appKey/appSecret" ;;
    0x02401002) log_warn "参数校验失败（也常按签名问题排查）→ 确认签名无误后核对字段/必填项" ;;
    0x02401003) log_warn "签名校验失败 → 设 HIK_SIGN_DEBUG=1 打印 StringToSign，与海康回显逐行对比；核对 AK/SK 是否配套、有无 CRLF/尾部空格" ;;
    0x02401008) log_warn "API 接口未授权 → 让海康给该 appKey 勾选接口白名单" ;;
    0x0240101b~1d) log_warn "合作方 IP/MAC 受限 → 用容器实际出口 IP 加白名单（docker exec <容器> wget -qO- https://api.ipify.org）" ;;
    0x02401021|0x02401022) log_warn "请求/返回 JSON 解析异常 → 核对字段名与类型" ;;
    0x02401030|0x02401031|0x02401032|0x02401033|0x02401034|0x02401035|0x02401037) log_warn "海康后端服务不可用 → 可重试；持续失败找基础设施方" ;;
    0x02401036|0x0240103b) log_warn "接口调用频率受限 → 降频/退避" ;;
    0x0240104b) log_warn "api url error → 签名已通过！只是路径不存在，别再查 AK/SK/证书" ;;
    0x00072001) log_warn "必填参数为空 → 补 orgIndexCode 等必填项" ;;
    0x00072002|0x00072003|0x00072005) log_warn "参数无效 → 对照文档核字段" ;;
    0x00072203|0x00072204) log_warn "License 受限 → 海康侧 License 未包含该功能" ;;
    0x09a05002|0x09a05206) log_warn "人员已存在 → 回查人员是否可见：可见收敛为已同步；不可见换 personId 代数" ;;
    0x0|0|0x00|"") return 0 ;;
    *) log_warn "未映射的海康业务码：${code}" ;;
  esac
}

_hik_judge() {
  local label="$1" body="$2" code="$3"
  if [[ "$code" != "200" ]]; then
    log_err "${label}：HTTP ${code}（401/403=签名或白名单，404=路径前缀不对，5xx=网关侧）"
    return 1
  fi
  local bcode
  bcode=$(_json_get "$body" code)
  if [[ -z "$bcode" ]]; then
    log_warn "${label}：HTTP 200 但响应里没有 code 字段（可能非 JSON 响应）：${body:0:200}"
    return 0
  fi
  if [[ "$bcode" == "0" ]]; then
    log_ok "${label}：code=0"
    return 0
  fi
  local msg
  msg=$(_json_get "$body" msg)
  log_err "${label}：code=${bcode} msg=${msg}"
  _hik_explain_code "$bcode" "$msg"
  return 1
}

# ---- 子命令 ----
do_ping() {
  require_env HIK_BASE_URL || return 1
  local hostport host port
  hostport="${HIK_BASE_URL#https://}"
  hostport="${hostport#http://}"
  hostport="${hostport%%/*}"
  host="${hostport%%:*}"
  if [[ "$hostport" == *:* ]]; then
    port="${hostport##*:}"
  elif [[ "$HIK_BASE_URL" == https://* ]]; then
    port=443
  else
    port=80
  fi
  log_info "L1 网络：host=${host} port=${port}"

  if command -v getent >/dev/null 2>&1; then
    getent hosts "$host" || log_warn "DNS 解析失败"
  elif command -v dscacheutil >/dev/null 2>&1; then
    dscacheutil -q host -a name "$host" | head -4 || log_warn "DNS 解析失败"
  fi

  if command -v nc >/dev/null 2>&1; then
    nc -zv -w 5 "$host" "$port" && log_ok "TCP ${host}:${port} 可达" || log_warn "TCP ${host}:${port} 不通"
  else
    log_warn "未安装 nc，跳过 TCP 探测"
  fi

  local -a tls_args=()
  if [[ -n "${HIK_CA_CERT:-}" ]]; then
    tls_args=(--cacert "$HIK_CA_CERT")
  elif [[ "${HIK_INSECURE:-1}" == "1" ]]; then
    tls_args=(-k)
  fi
  local code
  code=$(curl -sS "${tls_args[@]}" -o /dev/null -w '%{http_code}' --max-time 15 "${HIK_BASE_URL%/}/artemis/" 2>/dev/null) || true
  [[ -z "$code" ]] && code="000"
  if [[ "$code" == "000" ]]; then
    log_err "HTTPS 探测失败（DNS/TCP/TLS 不通）"
    return 1
  fi
  log_ok "HTTPS 探测 HTTP=${code}（401/403/404/405 都算网络链路已通）"
  return 0
}

do_call() {
  local method="${1:-}" path="${2:-}" body="${3:-}" query="${4:-}"
  if [[ -z "$method" || -z "$path" ]]; then
    log_err "用法：hik-api.sh call METHOD PATH [BODY] [QUERY]"
    return 1
  fi
  require_cmd curl openssl || return 1
  require_env HIK_BASE_URL HIK_APP_KEY HIK_APP_SECRET || return 1

  _hik_http "$method" "$path" "$body" "$query" || return 1
  printf '%s' "$RESP_BODY"
  printf '\n' >&2
  printf -- '--- HTTP %s ---\n' "$RESP_HTTP" >&2

  _hik_judge "${method} ${path}" "$RESP_BODY" "$RESP_HTTP"
}

do_token() {
  local export_mode="${1:-}"
  require_cmd curl openssl || return 1
  require_env HIK_BASE_URL HIK_APP_KEY HIK_APP_SECRET || return 1

  local oauth_path="${HIK_OAUTH_TOKEN_PATH:-/api/v1/oauth/token}"
  # ⚠️ 换 token 时不带旧 access_token 头
  _hik_http POST "$oauth_path" "" "" 1 || return 1
  if ! _hik_judge "获取网关 token POST ${oauth_path}" "$RESP_BODY" "$RESP_HTTP" >&2; then
    return 1
  fi
  local token
  token=$(_json_get "$RESP_BODY" data.access_token)
  if [[ -z "$token" ]]; then
    log_err "响应里没有 data.access_token：${RESP_BODY}"
    return 1
  fi
  if [[ "$export_mode" == "--export" ]]; then
    printf 'export HIK_ACCESS_TOKEN=%s\n' "$token"
  else
    printf '%s\n' "$token"
  fi
  return 0
}

do_sign() {
  local method="${1:-}" path="${2:-}" body="${3:-}" query="${4:-}"
  if [[ -z "$method" || -z "$path" ]]; then
    log_err "用法：hik-api.sh sign METHOD PATH [BODY] [QUERY]"
    return 1
  fi
  require_cmd openssl || return 1
  require_env HIK_APP_KEY HIK_APP_SECRET || return 1
  if [[ "$body" == @* ]]; then
    local bf="${body#@}"
    [[ -f "$bf" ]] || { log_err "BODY 文件不存在：$bf"; return 1; }
    body=$(cat "$bf")
  fi
  local ts nonce date_hdr
  ts="${X_CA_TIMESTAMP:-$(_hik_ts_ms)}"
  nonce="${X_CA_NONCE:-$(openssl rand -hex 8)}"
  date_hdr="${X_CA_DATE:-$(_hik_date_gmt)}"
  _hik_sign "$method" "$path" "$body" "$query" "$ts" "$nonce" "$date_hdr"
  printf '\n'
}

usage() {
  sed -n '2,40p' "$0" | sed 's/^# \{0,1\}//'
}

case "${1:-help}" in
  ping)  do_ping ;;
  call)  shift; do_call "$@" ;;
  token) shift; do_token "$@" ;;
  sign)  shift; do_sign "$@" ;;
  help|-h|--help) usage ;;
  *) log_err "未知子命令：$1"; usage; exit 1 ;;
esac
