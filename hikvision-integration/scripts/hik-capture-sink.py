#!/usr/bin/env python3
"""
海康回调原文抓取接收器（跨项目复用）

用途：把海康 iSecure Center 的事件订阅 eventDest 临时指到本接收器（或经 nginx 转发），
抓一条真实推送看结构 / 请求头，校准 DTO 建模与验签策略。只依赖 Python 3 标准库。

用法：
    python3 hik-capture-sink.py --port 9099 --out /tmp/captures

每个请求落盘两个文件：
    <time>-<seq>.body        原始请求体（逐字节保存）
    <time>-<seq>.meta.json   method / path / headers / remote / 时间 / 大小

安全提示：落盘报文可能含人脸图片地址、身份证号等敏感信息，抓完请删除 captures 目录。

注意：本接收器不做 chunked 传输解码；海康推送一般带 Content-Length，若为空则 body 记为空。
"""

import argparse
import datetime
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_lock = threading.Lock()
_seq = 0


class CaptureHandler(BaseHTTPRequestHandler):
    server_version = "HikCaptureSink/1.0"

    def _handle(self):
        global _seq
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else b""

        content_type = self.headers.get("Content-Type") or ""
        # 海康真实形态常为 application/json;charset=UTF-8，也可能是 multipart（带图二进制）
        is_json = "json" in content_type.lower() or body[:1] in (b"{", b"[")

        now = datetime.datetime.now()
        with _lock:
            _seq += 1
            seq = _seq
        stem = f"{now.strftime('%Y%m%d-%H%M%S')}-{seq:03d}"
        out_dir = self.server.out_dir
        body_path = os.path.join(out_dir, stem + ".body")
        meta_path = os.path.join(out_dir, stem + ".meta.json")

        with open(body_path, "wb") as f:
            f.write(body)

        x_ca_headers = {
            k: v for k, v in self.headers.items() if k.lower().startswith("x-ca-")
        }
        meta = {
            "received_at": now.isoformat(timespec="milliseconds"),
            "method": self.command,
            "path": self.path,
            "client": self.client_address[0],
            "headers": dict(self.headers.items()),
            "x_ca_headers": x_ca_headers,
            "content_length": length,
            "body_file": os.path.basename(body_path),
        }
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)

        sig_hint = "有 x-ca-* 签名头" if x_ca_headers else "无 x-ca-* 头"
        print(
            f"[capture] {now.strftime('%H:%M:%S')} {self.command} {self.path} "
            f"{len(body)}B {sig_hint} -> {body_path}",
            flush=True,
        )
        if body and not is_json:
            print(
                f"[capture] 注意：body 不是 JSON（Content-Type={content_type!r}），"
                "可能为二进制/表单，已按原始字节保存",
                flush=True,
            )

        # 给海康回 200，避免它误判失败反复重投；业务侧不需要这里做任何处理
        resp = json.dumps({"code": "0", "msg": "ok"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json;charset=UTF-8")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)

    do_POST = _handle
    do_PUT = _handle
    do_GET = _handle
    do_DELETE = _handle

    def log_message(self, fmt, *args):
        # 默认 access log 太吵，打印由 _handle 负责
        return


def main():
    ap = argparse.ArgumentParser(description="海康回调原始报文抓取接收器")
    ap.add_argument("--port", type=int, default=9099, help="监听端口（默认 9099）")
    ap.add_argument("--bind", default="0.0.0.0", help="绑定地址（默认 0.0.0.0）")
    ap.add_argument("--out", default="./captures", help="落盘目录（默认 ./captures）")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    server = ThreadingHTTPServer((args.bind, args.port), CaptureHandler)
    server.out_dir = os.path.abspath(args.out)
    server.allow_reuse_address = True

    print(
        f"[capture] 监听 {args.bind}:{args.port}，落盘到 {server.out_dir}，Ctrl-C 停止",
        flush=True,
    )
    print(
        "[capture] 把海康事件订阅 eventDest 临时指向 "
        f"http://<本机地址>:{args.port}/ 任意路径即可收到推送",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[capture] 已停止", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
