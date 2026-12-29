#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
在 lldb 里运行的辅助脚本：从企业微信进程里抓 wxSQLite3 的「原始密钥 + 页号」。

为什么 hook dispatcher 而不是 MD5
--------------------------------
企微 5.0.13 arm64 主二进制里，页级 codec 的调度函数在文件地址 0x100294840。
它的调用约定（逆向自 0x100294ac4 / 0x100294930 两条实际路径）：

    x0 = codec ctx
    x1 = 页号（1 起；页 1 走特殊分支：0x1002121fc `cmp w20,#1`）
    x2 = 0 = 解密 / 非 0 = 加密
    x3 = 16 字节「原始密钥材料」的指针（读路径是 ctx+0x08）
    x4 = 输入缓冲区
    x5 = 长度（字节）
    x6 = 输出缓冲区

函数内部做的是（path A，0x100294ac4）：

    sp[0x00:0x10] = *(x3)                 ← 16 字节原始密钥
    sp[0x10:0x14] = LE32(x1)             ← 页号
    sp[0x14:0x18] = "sAlT"               ← 常量表 0x10b44fe60
    MD5(sp, 24) -> sp[0x18]              ← 页密钥
    LCG(x1+1) ×4 -> MD5 -> sp[0x28]      ← IV（常量 0x100298498）

所以在 dispatcher 入口断住，一次就能同时拿到**原始密钥**和**页号**，
不需要知道任何结构体布局，也不用去猜页号的偏移基准。

之前 hook MD5 的方案作废：MD5 在企微里调用极频繁，每次都会停一次进程，
会把应用拖到不可用；而且两个 MD5 包装函数签名还不一样
（0x100294cd8 是 (data,len,out)，0x100294c34 是 (ctx,data,len,out)）。

安全约束
--------
* 只读 16 字节密钥材料，**不导出内存快照**，不碰聊天内容；
* 密钥**不打印到终端**，只写进 0600 的本地文件。

lldb 踩坑记录
-------------
* attach 场景下 ``SBBreakpoint.SetScriptCallbackFunction`` 不触发，
  要用 ``SetCommandLineCommands``（必须用 ``SBStringList`` + ``AppendString``）；
* 断点命令里取帧用 ``process.GetSelectedThread().GetFrameAtIndex(0)``，
  ``target.GetFrameAtIndex()`` 会抛异常；
* 断点命令列表里 ``continue`` 必须单独一条（``breakpoint command add -o`` 只保留最后一条）。

用法：
    lldb -p <pid> -b \
         -o "command script import wecom_keycap.py" \
         -o "keycap_setup /tmp/cap.json" \
         -o "process continue" -o "keycap_finish" -o "process detach" -o "quit"
"""

import json
import os
import struct

import lldb

# codec dispatcher 在 arm64 切片里的文件地址（切片 vmaddr 基址 = 0x100000000）
CODEC_FILE_ADDR = 0x100294840

# 该切片 __TEXT 段的 vmaddr 基址（文件地址 -> 运行地址的换算用）
SLICE_VMADDR_BASE = 0x100000000

# dispatcher 入口的第一条指令是 `adr x17, ...` = 0x100000b1（小端 b1 00 00 10）。
# 解析出运行地址后读 4 个字节比对，防止解析到错误的地址把进程打挂。
EXPECTED_PROLOGUE = b"\xb1\x00\x00\x10"

RAW_LEN = 16
MAX_HITS = 400          # 抓够这么多条就撤掉断点（应用恢复正常速度）
MIN_PGNO = 1
MAX_PGNO = 10 ** 7

_state = {
    "target": None,
    "process": None,
    "out": None,
    "count": 0,
    "hits": 0,
    "seen": set(),
    "bps": [],
}


def _read(proc, addr, size):
    if addr == 0 or size <= 0:
        return None
    err = lldb.SBError()
    data = proc.ReadMemory(addr, size, err)
    if not err.Success() or not data or len(data) < size:
        return None
    return bytes(data)


def _entropy_ok(buf):
    """密钥材料粗筛：不能是全 0 / 全同字节这种明显不是密钥的东西。"""
    if len(set(buf)) < 8:
        return False
    return any(buf)


def capture():
    """断点命令：抓一条 (页号, 原始密钥) + 诊断信息。

    额外记下：
      * ctx_off —— 密钥指针相对 ctx 的偏移（正常应该是 8 或 0x1c）；
        如果是个奇怪的数，说明这次命中的不是读/写页路径。
      * raw2    —— ctx+0x1c 的第二块 16 字节（另一把密钥的候选）。
      * len/mode —— 本次加密的数据长度和 ctx 的 mode 字段。
    """
    try:
        process = _state.get("process")
        target = _state.get("target")
        if not process or not target:
            return

        thread = process.GetSelectedThread()
        if not thread.IsValid():
            return
        frame = thread.GetFrameAtIndex(0)
        if not frame.IsValid():
            return

        _state["hits"] += 1

        ctx = frame.FindRegister("x0").GetValueAsUnsigned()
        pgno = frame.FindRegister("x1").GetValueAsUnsigned() & 0xFFFFFFFF
        flag = frame.FindRegister("x2").GetValueAsUnsigned() & 0xFFFFFFFF
        key_ptr = frame.FindRegister("x3").GetValueAsUnsigned()
        length = frame.FindRegister("x5").GetValueAsUnsigned() & 0xFFFFFFFF

        raw = _read(process, key_ptr, RAW_LEN)
        if raw is None or not _entropy_ok(raw):
            return

        # 诊断：ctx 相对偏移 / 第二块密钥 / mode 字段
        ctx_off = (key_ptr - ctx) & 0xFFFFFFFFFFFFFFFF
        raw2 = _read(process, ctx + 0x1C, RAW_LEN)
        mode = _read(process, ctx + 0x48, 4)

        sig = (pgno, raw)
        if sig in _state["seen"]:
            return
        _state["seen"].add(sig)

        rec = {
            "kind": "rawkey",
            "pgno": pgno,
            "enc": 1 if flag else 0,
            "raw": raw.hex(),
            "ctx_off": ctx_off,
            "len": length,
        }
        if raw2:
            rec["raw2"] = raw2.hex()
        if mode:
            rec["mode"] = int.from_bytes(mode, "little")

        out = _state.get("out")
        if out is not None:
            out.write(json.dumps(rec) + "\n")
            out.flush()
        _state["count"] += 1

        if _state["count"] >= MAX_HITS:
            for bid in _state.get("bps", []):
                target.BreakpointDelete(bid)
    except Exception:
        # 抓取失败不能打断 lldb 的会话
        pass


def _runtime_candidates(target, file_addr):
    """列出可能的运行地址（主二进制是 fat 二进制，解析方式不止一种）。

    顺序无所谓——调用方会用「首指令自检」挑出正确的那个。
    """
    cands = []

    def add(v):
        if v and v != lldb.LLDB_INVALID_ADDRESS and v not in cands:
            cands.append(v)

    try:
        sa = target.ResolveFileAddress(file_addr)
        if sa.IsValid():
            add(sa.GetLoadAddress(target))
    except Exception:
        pass

    try:
        sa0 = target.ResolveFileAddress(SLICE_VMADDR_BASE)
        if sa0.IsValid():
            add(sa0.GetLoadAddress(target) + (file_addr - SLICE_VMADDR_BASE))
    except Exception:
        pass

    for i in range(target.GetNumModules()):
        m = target.GetModuleAtIndex(i)
        try:
            fname = m.GetFileSpec().GetFilename() or ""
        except Exception:
            fname = ""
        if "企业微信" not in fname and "WeWork" not in fname:
            continue
        try:
            hdr = m.GetObjectFileHeaderAddress().GetLoadAddress(target)
        except Exception:
            hdr = lldb.LLDB_INVALID_ADDRESS
        add(hdr + (file_addr - SLICE_VMADDR_BASE))

    return cands


def cmd_keycap_setup(debugger, command, result, internal_dict):
    """keycap_setup <输出文件> [文件地址]"""
    args = command.split()
    if not args:
        print("[keycap] 用法: keycap_setup <输出文件> [文件地址]")
        return

    out_path = os.path.abspath(args[0])
    file_addr = CODEC_FILE_ADDR
    if len(args) > 1:
        try:
            file_addr = int(args[1], 0)
        except ValueError:
            print("[keycap] 文件地址参数不合法")
            return

    target = debugger.GetSelectedTarget()
    process = target.GetProcess()
    if not process or not process.IsValid():
        print("[keycap] 没有有效的目标进程")
        return

    cands = _runtime_candidates(target, file_addr)
    if not cands:
        print("[keycap] 解析地址 0x%x 失败（架构不匹配？）" % file_addr)
        return

    # 自检：运行地址处的指令必须和文件里一致，否则说明解析错了，不能下断点
    la = None
    for c in cands:
        if _read(process, c, 4) == EXPECTED_PROLOGUE:
            la = c
            break
    if la is None:
        print("[keycap] 自检失败：候选运行地址 %s 处的指令都不是预期值，"
              "不下断点（架构/版本不匹配？）"
              % ", ".join("0x%x" % c for c in cands))
        return

    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    out = os.fdopen(fd, "w")

    _state.update({
        "target": target,
        "process": process,
        "out": out,
        "count": 0,
        "hits": 0,
        "seen": set(),
        "bps": [],
    })

    cmds = lldb.SBStringList()
    cmds.AppendString("script wecom_keycap.capture()")
    cmds.AppendString("continue")

    bp = target.BreakpointCreateByAddress(la)
    bp.SetCommandLineCommands(cmds)
    _state["bps"].append(bp.GetID())
    slide = la - (file_addr - SLICE_VMADDR_BASE)
    print("[keycap] 断点 %d: 文件地址 0x%x → 运行地址 0x%x（slide 0x%x，自检通过）"
          % (bp.GetID(), file_addr, la, slide))

    print("[keycap] 已在 codec dispatcher 上设好断点，开始抓取…")
    print("[keycap] 抓取期间请在企业微信里点开任意一个聊天（让它读库 → 触发页密钥派生）")


def cmd_keycap_finish(debugger, command, result, internal_dict):
    """keycap_finish：收尾（关文件、报条数，不打印密钥）。"""
    out = _state.get("out")
    if out is not None:
        try:
            out.close()
        except Exception:
            pass
        _state["out"] = None
    print("[keycap] 命中 %d 次，记下 %d 条（页号+原始密钥；密钥不在终端显示）"
          % (_state.get("hits", 0), _state.get("count", 0)))


def __lldb_init_module(debugger, internal_dict):
    debugger.HandleCommand(
        "command script add -f wecom_keycap.cmd_keycap_setup keycap_setup")
    debugger.HandleCommand(
        "command script add -f wecom_keycap.cmd_keycap_finish keycap_finish")
