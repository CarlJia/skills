#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""企微 wxSQLite3 库的解密支持（算法已从二进制逐条确认）。

算法（全部来自对 /Applications/企业微信.app 的 arm64 切片反汇编）
--------------------------------------------------------------
* 页密钥  = MD5( key16 ‖ LE32(pgno) ‖ "sAlT" )
             （"sAlT" 是 __TEXT,__const 0x10b44fe60 处的 4 字节常量）
* IV      = MD5( 4×LE32(LCG(pgno+1)) )
             LCG: q = pgno+1 向零取整除以 52774；
                  z' = (z + q*(-52774))*40692 + q*(-3791)，为负再加 2147483399
             （常量在 0x100298498）
* 密码算法 = OpenSSL EVP AES-128-CBC（EVP_aes_128_cbc + EVP_CipherInit_ex），
             解密方向，不填充
* 磁盘页 1 布局：
      [0:8]    每账号常量标记
      [8:16]   密文首块 C0 的前 8 字节（被明文片段覆盖后备份在此）
      [16:24]  **明文**页头片段
      [24:32]  密文首块 C0 的后 8 字节
      [32:]    密文 C1..
    读路径（0x1002121f4）会把 [8:16] 拷回 [16:24] 再原地解密 [16:16+4080]，
    解密后校验前 8 字节 == [16:24]（企微自己的校验，见 0x100212290）。
    页 ≥2 就是整页 4096 字节密文。

两个坑
------
1. CCCrypt 的第一个参数：0 = kCCEncrypt，**1 = kCCDecrypt**。传 0 会得到
   “拿密文再加密一次”的垃圾。
2. 解密出来的页 1 头部偏移 18/19 = 2/2（WAL 模式）。sqlite3 的 deserialize()
   不接受 WAL 库，需在内存副本里改成 1/1。
"""

import ctypes
import hashlib
import os
import struct

PAGE_SZ = 4096
SALT = bytes((0x73, 0x41, 0x6C, 0x54))          # "sAlT"

_LIB = None


def _lib():
    global _LIB
    if _LIB is None:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        lib.CCCrypt.restype = ctypes.c_int
        lib.CCCrypt.argtypes = [
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_size_t,
            ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
        ]
        _LIB = lib
    return _LIB


def aes_cbc_decrypt(key, iv, data):
    """AES-128-CBC 解密，无填充。"""
    n = len(data)
    if n == 0 or n % 16:
        return None
    out = ctypes.create_string_buffer(n)
    moved = ctypes.c_size_t(0)
    buf = ctypes.create_string_buffer(data, n)
    st = _lib().CCCrypt(
        1, 0, 0x0004 | 0x10000, key, len(key), iv,
        buf, n, out, n, ctypes.byref(moved),
    )
    if st != 0 or moved.value != n:
        return None
    return out.raw[:n]


def _modmult(a, b, c, m, s):
    """反汇编还原的 LCG 一步（32 位语义，向零取整）。"""
    q = abs(s) // abs(a)
    if (s < 0) != (a < 0):
        q = -q
    nxt = (s - a * q) * b - c * q
    if nxt < 0:
        nxt += m
    return nxt & 0xFFFFFFFF


def iv_for(pgno):
    z = (pgno + 1) & 0xFFFFFFFF
    buf = b""
    for _ in range(4):
        z = _modmult(52774, 40692, 3791, 2147483399, z)
        buf += struct.pack("<I", z)
    return hashlib.md5(buf).digest()


def page_key(raw16, pgno):
    return hashlib.md5(raw16 + struct.pack("<I", pgno & 0xFFFFFFFF) + SALT).digest()


def decrypt_page(raw16, pgno, disk_page):
    """把一个磁盘页还原成明文页（4096 字节）。"""
    pk = page_key(raw16, pgno)
    iv = iv_for(pgno)
    if pgno == 1:
        ct = disk_page[8:16] + disk_page[24:4096]
        pt = aes_cbc_decrypt(pk, iv, ct)
        if pt is None:
            return None
        return b"SQLite format 3\x00" + pt
    return aes_cbc_decrypt(pk, iv, disk_page)


def decrypt_db(raw16, path):
    """整库解密，返回明文 bytes（只在内存里）。"""
    with open(path, "rb") as f:
        disk = f.read()
    n = (len(disk) + PAGE_SZ - 1) // PAGE_SZ
    out = bytearray()
    for pgno in range(1, n + 1):
        chunk = disk[(pgno - 1) * PAGE_SZ: pgno * PAGE_SZ]
        if len(chunk) < PAGE_SZ:
            chunk = chunk + b"\x00" * (PAGE_SZ - len(chunk))
        pt = decrypt_page(raw16, pgno, chunk)
        if pt is None:
            raise RuntimeError("第 %d 页解密失败" % pgno)
        out += pt
    data = bytearray(out)
    # deserialize() 不接受 WAL 模式的头
    if len(data) >= 20:
        data[18] = 1
        data[19] = 1
    return bytes(data)


def load_sqlite(raw16, path):
    """解密并直接在内存里打开，返回 sqlite3.Connection。"""
    import sqlite3
    data = decrypt_db(raw16, path)
    con = sqlite3.connect(":memory:")
    con.deserialize(data)
    return con


def load_key(capture_path, index=0):
    """从 lldb 抓取结果里按可信度取第 index 把原始密钥。"""
    import json
    recs = []
    with open(capture_path, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                recs.append(json.loads(line))
            except Exception:
                continue

    def sane(r):
        off = r.get("ctx_off")
        ln = r.get("len")
        return (isinstance(off, int) and 0 <= off <= 256
                and isinstance(ln, int) and ln in (4096, 4080, 1024, 2048, 512))

    by_key = {}
    for r in recs:
        for field in ("raw", "raw2"):
            h = r.get(field)
            if not isinstance(h, str) or len(h) != 32:
                continue
            b = bytes.fromhex(h)
            score = (100 if sane(r) else 0) + (10 if field == "raw" else 0) \
                + (5 if r.get("pgno") in (1, 2) else 0)
            if b not in by_key or score > by_key[b]:
                by_key[b] = score
    ordered = [k for k, _ in sorted(by_key.items(), key=lambda kv: -kv[1])]
    if not ordered:
        raise RuntimeError("抓取文件里没有可用密钥")
    return ordered[index]


def load_keys(capture_path):
    """返回全部候选原始密钥（按可信度降序）。"""
    import json
    recs = []
    with open(capture_path, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                recs.append(json.loads(line))
            except Exception:
                continue

    def sane(r):
        off = r.get("ctx_off")
        ln = r.get("len")
        return (isinstance(off, int) and 0 <= off <= 256
                and isinstance(ln, int) and ln in (4096, 4080, 1024, 2048, 512))

    by_key = {}
    for r in recs:
        for field in ("raw", "raw2"):
            h = r.get(field)
            if not isinstance(h, str) or len(h) != 32:
                continue
            b = bytes.fromhex(h)
            score = (100 if sane(r) else 0) + (10 if field == "raw" else 0) \
                + (5 if r.get("pgno") in (1, 2) else 0)
            if b not in by_key or score > by_key[b]:
                by_key[b] = score
    return [k for k, _ in sorted(by_key.items(), key=lambda kv: -kv[1])]


def probe_db(raw16, path):
    """判断密钥是否对得上这个库（只解第 1、2 页，不整库解密）。

    注意：decrypt_page 给页 1 补的 "SQLite format 3\\0" 魔数是构造出来的，
    不能拿来当判据。真正的判据是页头各字段互相自洽：
      偏移 16 页大小 = 4096、偏移 28 库页数 = 文件实际页数、
      偏移 18/19 文件格式读写版本 ∈ {1,2}、偏移 24 与 92 的变更计数器相等、
      偏移 40 schema cookie 非 0、偏移 100 的 btree 类型合法，
      再加上第 2 页解出来也是合法 btree 页。
    """
    try:
        size = os.path.getsize(path)
    except OSError:
        return False
    npages = (size + PAGE_SZ - 1) // PAGE_SZ
    if npages < 2:
        return False
    with open(path, "rb") as f:
        head = f.read(PAGE_SZ * 2)
    if len(head) < PAGE_SZ * 2:
        return False
    pt = decrypt_page(raw16, 1, head[:PAGE_SZ])
    if pt is None or len(pt) < 101:
        return False
    if struct.unpack_from(">H", pt, 16)[0] != PAGE_SZ:        # 页大小
        return False
    if struct.unpack_from(">I", pt, 28)[0] != npages:          # 库页数
        return False
    if pt[18] not in (1, 2) or pt[19] not in (1, 2):          # 读写版本
        return False
    if pt[20] != 0 or pt[21] != 64 or pt[22] != 32 or pt[23] != 32:
        return False
    if struct.unpack_from(">I", pt, 24)[0] != struct.unpack_from(">I", pt, 92)[0]:
        return False                                           # 变更计数器
    if struct.unpack_from(">I", pt, 40)[0] == 0:               # schema cookie
        return False
    if pt[100] not in (0x0D, 0x05, 0x0A, 0x02, 0x0B):         # btree 类型
        return False
    p2 = decrypt_page(raw16, 2, head[PAGE_SZ:PAGE_SZ * 2])
    if p2 is None or len(p2) < 8:
        return False
    if p2[0] not in (0x0D, 0x05, 0x0A, 0x02, 0x0B, 0x00, 0x06, 0x07):
        return False
    return True


