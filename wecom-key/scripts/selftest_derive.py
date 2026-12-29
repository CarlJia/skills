#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""合成自检：造加密库 + 造 keycap 捕获文件 → wecom_keyderive.py 推导密钥 → 解密校验。

验证的是「从 keycap 捕获反推密钥」这条链路本身。
算法是 5.0.13 arm64 主二进制里确认的那套：

    page_key = MD5(raw ‖ LE32(pgno) ‖ "sAlT")
    IV       = MD5(4×LE32(LCG(pgno+1)))

捕获文件的格式是 keycap 实际写出来的：
    {"kind":"rawkey","pgno":<页号>,"enc":<0/1>,"raw":"<32 hex>"}

三个场景：
    1) 页号 1 起（和二进制一致）
    2) 页号 0 起（求解器要能自适应）
    3) 捕获里混进了别的库的密钥（求解器要能挑出对的那个）
"""

import json
import os
import struct
import shutil
import sqlite3
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from decrypt_db import derive_page_key, generate_iv, PAGE_SZ       # noqa: E402
from selftest_wxsqlite3 import cbc_encrypt, MAGIC                  # noqa: E402

RAW_KEY = bytes.fromhex("3f8c1d24b7e60a95c4d21f8e77b0d3a6")
OTHER_KEY = bytes.fromhex("a1b2c3d4e5f60718293a4b5c6d7e8f90")
DELTA = 0            # 参与 KDF/IV 的页号 = 文件页号 + DELTA


def kdf_pgno(page_no, hyp):
    if hyp[0] == "delta":
        return page_no + hyp[1]
    return hyp[1] if page_no == 1 else hyp[2]


def encrypt_page(raw_key, page, pno, hyp=("delta", 0)):
    kpg = kdf_pgno(pno, hyp)
    key = derive_page_key(raw_key, kpg, b"", "le32")
    iv = generate_iv(kpg)
    if pno == 1:
        c = cbc_encrypt(key, iv, page[16:PAGE_SZ])
        out = bytearray(PAGE_SZ)
        out[0:8] = MAGIC
        out[8:16] = c[0:8]
        out[16:24] = page[16:24]
        out[24:32] = c[8:16]
        out[32:PAGE_SZ] = c[16:]
        return bytes(out)
    return cbc_encrypt(key, iv, page)


def main(hyp=("delta", 0), noise=False):
    tmp = tempfile.mkdtemp(prefix="wxs_derive_")
    db_root = os.path.join(tmp, "Data")
    os.makedirs(db_root)
    plain = os.path.join(tmp, "plain.db")
    enc = os.path.join(db_root, "message.db")

    # 1) 造一个带 WAL 的明文库
    db = sqlite3.connect(plain)
    db.execute("PRAGMA page_size=4096")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE MESSAGE(LID INTEGER PRIMARY KEY, content TEXT)")
    for i in range(500):
        db.execute("INSERT INTO MESSAGE(content) VALUES (?)", ("消息%d" % i,))
    db.commit()
    db.close()

    # 2) 加密成 wxSQLite3 布局
    data = open(plain, "rb").read()
    n = (len(data) + PAGE_SZ - 1) // PAGE_SZ
    with open(enc, "wb") as f:
        for pno in range(1, n + 1):
            page = data[(pno - 1) * PAGE_SZ: pno * PAGE_SZ]
            page = page + b"\x00" * (PAGE_SZ - len(page))
            f.write(encrypt_page(RAW_KEY, page, pno, hyp))

    # 3) 造捕获文件（keycap 的实际格式）
    caps = os.path.join(tmp, "cap.json")
    with open(caps, "w") as f:
        if noise:
            for pno in (1, 2, 3):
                f.write(json.dumps({"kind": "rawkey", "pgno": pno, "enc": 0,
                                    "raw": OTHER_KEY.hex()}) + "\n")
        for pno in range(1, min(n, 6) + 1):
            f.write(json.dumps({"kind": "rawkey", "pgno": pno, "enc": 0,
                                "raw": RAW_KEY.hex()}) + "\n")

    # 4) 跑推导器
    keys = os.path.join(tmp, "dbkey.json")
    r = subprocess.run([sys.executable, os.path.join(HERE, "wecom_keyderive.py"),
                        "--captures", caps, "--db-root", db_root, "--out", keys],
                       capture_output=True, text=True)
    print(r.stdout.strip())
    if r.returncode != 0:
        print(r.stderr.strip())
        print("✗ 推导器失败")
        shutil.rmtree(tmp, ignore_errors=True)
        return 1

    # 5) 用推导出的密钥解密并校验
    data2 = json.load(open(keys))
    entries = {k: v for k, v in data2.items() if not k.startswith("_")}
    if not entries:
        print("✗ 没推出密钥")
        shutil.rmtree(tmp, ignore_errors=True)
        return 1
    ok = True
    for rel, info in entries.items():
        raw = bytes.fromhex(info["enc_key"])
        if raw != RAW_KEY:
            print("✗ 推出的密钥不对")
            ok = False
            continue
        spec = info.get("pgno") or {}
        got = (spec.get("mode"), spec.get("delta"), spec.get("page1"), spec.get("other"))
        if hyp[0] == "delta":
            want = ("delta", hyp[1], None, None)
        else:
            want = ("split", None, hyp[1], hyp[2])
        if got != want:
            print("✗ 页号映射不对：%s（应为 %s）" % (got, want))
            ok = False
        r2 = subprocess.run([sys.executable, os.path.join(HERE, "decrypt_db.py"),
                             "--db-root", db_root, "--keys-file", keys,
                             "--out-dir", os.path.join(tmp, "plain"), "--all"],
                            capture_output=True, text=True)
        print(r2.stdout.strip())
        con = sqlite3.connect(os.path.join(tmp, "plain", rel))
        cnt = con.execute("SELECT count(*) FROM MESSAGE").fetchone()[0]
        con.close()
        print("解密后消息数:", cnt)
        if cnt != 500:
            ok = False
    shutil.rmtree(tmp, ignore_errors=True)
    print("✓ 推导链路合成自检通过" if ok else "✗ 推导链路自检失败")
    return 0 if ok else 1


def run_case(hyp, noise, label):
    print("=== 场景: %s ===" % label)
    return main(hyp=hyp, noise=noise)


if __name__ == "__main__":
    ok = True
    ok &= run_case(("delta", 0), False, "页号 1 起（和二进制一致）") == 0
    ok &= run_case(("delta", -1), False, "页号 0 起（求解器要自适应）") == 0
    ok &= run_case(("split", 1, 0), False, "页 1 特殊、其余页另一个页号") == 0
    ok &= run_case(("delta", 0), True, "捕获里混进别的库的密钥") == 0
    sys.exit(0 if ok else 1)
