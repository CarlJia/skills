#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""合成自检：造一个明文 SQLite 库 → 按 wxSQLite3 加密 → 解密 → 比对 + integrity_check"""
import ctypes, os, sqlite3, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from decrypt_db import derive_page_key, generate_iv, decrypt_page, PAGE_SZ, SQLITE_HDR

LIB = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
LIB.CCCrypt.restype = ctypes.c_int
LIB.CCCrypt.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
                        ctypes.c_void_p, ctypes.c_size_t,
                        ctypes.c_void_p, ctypes.c_size_t,
                        ctypes.POINTER(ctypes.c_size_t)]
MAGIC = bytes.fromhex("bb36c00440c8c43c")


def cbc_encrypt(key, iv, data):
    out = ctypes.create_string_buffer(len(data))
    moved = ctypes.c_size_t(0)
    buf = ctypes.create_string_buffer(data, len(data))
    st = LIB.CCCrypt(0, 0, 0, key, len(key), iv, buf, len(data), out, len(data),
                     ctypes.byref(moved))
    assert st == 0 and moved.value == len(data), (st, moved.value)
    return out.raw[:moved.value]


def encrypt_page(raw_key, page, pno):
    key = derive_page_key(raw_key, pno)
    iv = generate_iv(pno)
    if pno == 1:
        c = cbc_encrypt(key, iv, page[16:PAGE_SZ])     # 4080 字节
        out = bytearray(PAGE_SZ)
        out[0:8] = MAGIC
        out[8:16] = c[0:8]
        out[16:24] = page[16:24]
        out[24:32] = c[8:16]
        out[32:PAGE_SZ] = c[16:]
        return bytes(out)
    return cbc_encrypt(key, iv, page)


def main():
    raw_key = bytes(range(16)) * 2
    raw_key = bytes.fromhex("00112233445566778899aabbccddeeff")
    tmp = tempfile.mkdtemp(prefix="wxs_test_")
    plain = os.path.join(tmp, "plain.db")
    enc = os.path.join(tmp, "enc.db")

    db = sqlite3.connect(plain)
    db.execute("PRAGMA page_size=4096")
    db.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT, blob BLOB)")
    for i in range(300):
        db.execute("INSERT INTO t(name, blob) VALUES (?, ?)",
                   ("名字%d" % i, bytes([i % 251]) * (i * 7 % 500)))
    db.commit()
    db.close()

    data = open(plain, "rb").read()
    npages = len(data) // PAGE_SZ
    with open(enc, "wb") as f:
        for pno in range(1, npages + 1):
            f.write(encrypt_page(raw_key, data[(pno - 1) * PAGE_SZ:pno * PAGE_SZ], pno))

    # 校验加密文件确实不是明文
    head = open(enc, "rb").read(24)
    assert not head.startswith(SQLITE_HDR), "加密文件不应以明文 magic 开头"
    assert head[:8] == MAGIC, "魔数不对"
    assert head[16:24] == data[16:24], "明文头片段位置不对"

    # 解密并逐页比对
    enc_data = open(enc, "rb").read()
    bad = 0
    for pno in range(1, npages + 1):
        got = decrypt_page(raw_key, enc_data[(pno - 1) * PAGE_SZ:pno * PAGE_SZ], pno)
        want = data[(pno - 1) * PAGE_SZ:pno * PAGE_SZ]
        if got != want:
            bad += 1
            if bad == 1:
                print("  页 %d 不一致" % pno)
    print("页数 %d，逐页比对不一致 %d 页" % (npages, bad))
    assert bad == 0

    # 解密后的库要能被 sqlite 打开
    out = os.path.join(tmp, "dec.db")
    with open(out, "wb") as f:
        for pno in range(1, npages + 1):
            f.write(decrypt_page(raw_key, enc_data[(pno - 1) * PAGE_SZ:pno * PAGE_SZ], pno))
    d2 = sqlite3.connect(out)
    ic = d2.execute("PRAGMA integrity_check").fetchone()[0]
    n = d2.execute("SELECT count(*) FROM t").fetchone()[0]
    d2.close()
    print("integrity_check =", ic, "，行数 =", n)
    assert ic == "ok" and n == 300

    print("✓ 合成自检通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
