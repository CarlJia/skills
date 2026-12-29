#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
在 lldb 里运行的辅助脚本：扫描企业微信进程内存，捞出 wxSQLite3 的 codec 结构体。

背景（5.0.13 arm64 静态分析）
-----------------------------
页密钥派生函数的入参 x0 指向一个「codec 描述符」，布局是：

    +0x00  u64  key_len     （原始密钥长度，16 或 32）
    +0x08  u32  mode        （2 = 走密钥派生分支）
    +0x10  u64  slot
    +0x18  ...  原始密钥材料（key_len 字节）

另外每次加密/解密都会分配一个 528 字节的「cipher ctx」：

    +0x00  u8   flag        （=1）
    +0x04  u32  counter
    +0x08  ...  16 字节的 AES 密钥（派生出来的，或直接拷进来的）

这两个结构体在堆上，于是可以在内存里按特征把它们找出来，
把里面的密钥材料写进本地文件（**不打印到终端**）。

注意：只在 lldb 进程内做正则/特征搜索，**不会把内存快照落盘**。

用法：
    lldb -p <pid> -b -o "command script import wecom_descscan.py" \
         -o "descscan /tmp/cands.json" -o "quit"
"""

import json
import os
import re
import struct

import lldb

CHUNK = 4 * 1024 * 1024
OVERLAP = 0x200
MAX_REGION = 512 * 1024 * 1024

# 可能的 key_len（u64 小端），用 memmem 快搜
KEY_LENS = (8, 12, 16, 20, 24, 28, 32, 40, 48, 64)

# cipher ctx：+0x00 = 0x01，+0x04 = u32 计数（<=8）
CTX_RE = re.compile(rb"\x01[\x00-\xff]{3}[\x00-\x08]\x00\x00\x00")

# macOS 用户态指针范围（用来过滤掉「碰巧像结构体」的噪声）
USERPTR_LO = 0x0000100000000000
USERPTR_HI = 0x0000800000000000


def _looks_ptr(v):
    return USERPTR_LO < v < USERPTR_HI


def _entropy(buf):
    """至少 8 个不同字节，且不全 0 —— 密钥材料的粗筛。"""
    if len(set(buf)) < 8:
        return False
    return any(buf)


def _scan_desc(chunk, base, out, seen, cnt):
    """按「小 u64 key_len + 小 u32 mode」特征找描述符。"""
    for kl in KEY_LENS:
        needle = struct.pack("<Q", kl)
        pos = 0
        while True:
            i = chunk.find(needle, pos)
            if i < 0:
                break
            pos = i + 1
            off = i + 8
            if off + 4 > len(chunk):
                continue
            mode = struct.unpack_from("<I", chunk, off)[0]
            if mode != 2:                 # 只有 mode==2 才是「带密钥」的分支
                continue
            if i + 0x18 + 32 > len(chunk):
                continue
            slot = struct.unpack_from("<Q", chunk, i + 0x10)[0]
            if not _looks_ptr(slot):      # +0x10 必须是指向密钥缓冲区的指针
                continue
            mat = i + 0x18
            addr = base + i
            if addr % 8 != 0:            # 描述符 8 字节对齐
                continue
            material = bytes(chunk[mat:mat + 32])
            if not _entropy(material[:kl]):
                continue
            sig = ("desc", material)
            if sig in seen:
                continue
            seen.add(sig)
            cnt[0] += 1
            out.write(json.dumps({
                "kind": "desc",
                "addr": "0x%x" % addr,
                "key_len": kl,
                "mode": mode,
                "raw": material.hex(),
            }) + "\n")


def _scan_ctx(chunk, base, out, seen, cnt):
    """按 cipher ctx 的特征找派生出来的 AES 密钥。"""
    for m in CTX_RE.finditer(chunk):
        i = m.start()
        key_off = i + 8
        if key_off + 16 > len(chunk):
            continue
        addr = base + i
        if addr % 8 != 0:
            continue
        key = bytes(chunk[key_off:key_off + 16])
        if not _entropy(key):
            continue
        sig = ("ctx", key)
        if sig in seen:
            continue
        seen.add(sig)
        cnt[0] += 1
        out.write(json.dumps({
            "kind": "ctx",
            "addr": "0x%x" % addr,
            "key": key.hex(),
        }) + "\n")


def cmd_descscan(debugger, command, result, internal_dict):
    """descscan <输出文件>"""
    args = command.split()
    if not args:
        print("[descscan] 用法: descscan <输出文件>")
        return
    out_path = os.path.abspath(args[0])

    target = debugger.GetSelectedTarget()
    process = target.GetProcess()
    if not process or not process.IsValid():
        print("[descscan] 没有有效的目标进程")
        return

    fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    out = os.fdopen(fd, "w")
    seen = set()
    c_desc = [0]
    c_ctx = [0]
    last_report = 0

    regions = process.GetMemoryRegions()
    total = 0
    n_desc = 0
    n_ctx = 0

    for i in range(regions.GetSize()):
        ri = lldb.SBMemoryRegionInfo()
        try:
            if not regions.GetMemoryRegionAtIndex(i, ri):
                continue
            base = ri.GetRegionBase()
            end = ri.GetRegionEnd()
            readable = bool(ri.IsReadable())
            writable = bool(ri.IsWritable())
        except Exception:
            continue
        if not readable or not writable:
            continue
        size = end - base
        if size <= 0 or size > MAX_REGION:
            continue

        off = 0
        tail = b""
        while off < size:
            want = min(CHUNK, size - off)
            err = lldb.SBError()
            data = process.ReadMemory(base + off, want, err)
            if not err.Success() or not data:
                break
            blob = tail + bytes(data)
            blob_base = base + off - len(tail)
            _scan_desc(blob, blob_base, out, seen, c_desc)
            _scan_ctx(blob, blob_base, out, seen, c_ctx)
            total += len(blob)
            tail = blob[-OVERLAP:] if len(blob) >= OVERLAP else blob
            off += len(data)
        out.flush()
        if total - last_report >= 512 * 1024 * 1024:
            last_report = total
            print("[descscan] 已扫 %.0f MB…" % (total / 1048576.0))

    n_desc, n_ctx = c_desc[0], c_ctx[0]
    out.close()
    print("[descscan] 扫完 %.1f MB，描述符候选 %d 个、ctx 候选 %d 个 → %s"
          % (total / 1048576.0, n_desc, n_ctx, out_path))
    print("[descscan] 候选内容不在终端显示")


def __lldb_init_module(debugger, internal_dict):
    debugger.HandleCommand(
        "command script add -f wecom_descscan.cmd_descscan descscan")
