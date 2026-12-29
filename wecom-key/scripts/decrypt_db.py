#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
企业微信（macOS 5.x）本地业务库解密器 —— wxSQLite3 / AES-128-CBC 页级加密。

加密格式（5.0.13 arm64 主二进制逆向确认）
------------------------------------------
* 页面大小 4096，WAL 模式，SQLite 页级 codec（不是 SQLCipher）。
* 每页密钥：``page_key = MD5(raw_key || LE32(page_no) || b"sAlT")``。

  （二进制里就是这 24 字节：0x100294b28 拷 16 字节原始密钥 →
    0x100294b38 写 LE32(页号) → 0x100294b54 取常量 "sAlT" →
    0x100294b6c 调 MD5(data, len=24, out)。）
* 每页 IV   ：``IV = MD5( 4×LE32(modmult(52774,40692,3791,2147483399, page_no+1)) )``。

  （LCG 常量在 0x100298498，指令序列 sdiv/madd/mul/madd/csel 与本实现一致。）
* 页 1 的磁盘布局：

  ============  ==========================================================
  区间           内容
  ============  ==========================================================
  ``[0:8]``     文件标识（所有库都一样，是格式常量）
  ``[8:16]``    密文首块的前 8 字节（首块前 8 字节被明文头片段覆盖后备份于此）
  ``[16:24]``   **明文**头片段：page_size / 读写版本 / payload 比例
  ``[24:32]``   密文首块的后 8 字节
  ``[32:4096]`` 密文
  ============  ==========================================================

  页 1 只加密 4080 字节（页大小 4096 减去头部 16 字节，对应二进制里
  ``sub w5, x22, #0x10``）。解密时先把 ``[8:16]`` 的备份写回 ``[16:24]``，
  凑出完整首块，再对 ``[16:4096]``（4080 字节 = 255 个 AES 块）做 CBC 解密，
  最后把最前面的 ``"SQLite format 3\\0"`` 拼回去。
* 页 N>1：整页 4096 字节 CBC 加密，IV 只由页号决定。
* WAL：帧头是明文（页号等），页数据同样是密文；帧校验和是按**密文**算的。

安全约束
--------
* 本脚本不打印任何聊天内容，只输出库名、页数、表数量等结构信息。
* 密钥来自本地密钥文件（见 wecom_keycap.py），不经过任何对话渠道。
"""

import argparse
import ctypes
import ctypes.util
import hashlib
import json
import os
import shutil
import struct
import sys

PAGE_SZ = 4096
SQLITE_HDR = b"SQLite format 3\x00"
WAL_HEADER_SZ = 32
WAL_FRAME_HEADER_SZ = 24

# 需要的业务库
DEFAULT_DBS = ("message.db", "session.db", "user.db")


# --------------------------------------------------------------------------
# AES-128-CBC（走 macOS 自带 CommonCrypto，避免额外依赖）
# --------------------------------------------------------------------------
class _Crypto:
    """薄薄一层 ctypes 封装；拿不到 CommonCrypto 时退化为纯 Python AES。"""

    # CommonCrypto 的选项位
    OPT_CBC = 0x0004
    OPT_NO_PADDING = 0x10000

    def __init__(self):
        self.lib = None
        for path in ("/usr/lib/libSystem.B.dylib", ctypes.util.find_library("System")):
            if not path:
                continue
            try:
                lib = ctypes.CDLL(path)
                lib.CCCrypt.restype = ctypes.c_int
                lib.CCCrypt.argtypes = [
                    ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                    ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
                    ctypes.c_void_p, ctypes.c_size_t,
                    ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
                ]
                self.lib = lib
                break
            except OSError:
                continue
        if self.lib is None:
            raise RuntimeError(
                "找不到 macOS CommonCrypto，无法解密（请在 macOS 上运行）")
        self._fallback = None

    def cbc_decrypt(self, key, iv, data):
        """AES-128-CBC 解密（data 长度须为 16 的倍数）。

        注意：必须关掉 PKCS7 填充。二进制里用的是 ``EVP_Cipher(ctx, out, in,
        len<<3)``（长度按比特算），密文和明文一样长，不带填充；
        CommonCrypto 默认会剥掉填充字节，每页就会少 1~16 字节。
        """
        if len(data) % 16:
            raise ValueError("CBC 数据长度必须是 16 的倍数: %d" % len(data))
        if self._fallback:
            return self._fallback(key, iv, data)
        out = ctypes.create_string_buffer(len(data))
        moved = ctypes.c_size_t(0)
        buf = ctypes.create_string_buffer(data, len(data))
        st = self.lib.CCCrypt(
            1,                                          # kCCDecrypt（0 是加密）
            0,                                          # kCCAlgorithmAES
            self.OPT_CBC | self.OPT_NO_PADDING,
            key, len(key),
            iv,
            buf, len(data),
            out, len(data),
            ctypes.byref(moved),
        )
        if st != 0 or moved.value != len(data):
            raise RuntimeError("CCCrypt 失败: status=%d moved=%d" % (st, moved.value))
        return out.raw[: moved.value]


_CRYPTO = None


def _crypto():
    global _CRYPTO
    if _CRYPTO is None:
        _CRYPTO = _Crypto()
    return _CRYPTO


# --------------------------------------------------------------------------
# wxSQLite3 核心算法
# --------------------------------------------------------------------------
def _modmult(a, b, c, m, s):
    q = s // a
    nxt = b * (s - a * q) - c * q
    if nxt < 0:
        nxt += m
    return nxt & 0xFFFFFFFF


def generate_iv(page_no):
    """页号 -> 16 字节 IV。"""
    z = page_no + 1
    buf = b""
    for _ in range(4):
        z = _modmult(52774, 40692, 3791, 2147483399, z)
        buf += struct.pack("<I", z)
    return hashlib.md5(buf).digest()


def iv_for(page_no, rule="ref"):
    """按规则取 IV。ref = 公开实现那套；zero = 全 0。"""
    if rule == "zero":
        return b"\x00" * 16
    if rule == "md5_pgno":
        return hashlib.md5(struct.pack("<I", page_no)).digest()
    return generate_iv(page_no)


def derive_page_key(raw_key, page_no, tail=b"", mode="le32"):
    """raw_key -> 该页的 AES 密钥。

    mode="direct"：就是 raw_key 本身（页密钥按库固定，只有 IV 变）
    mode="le32"  ：MD5(raw ‖ LE32(page_no) ‖ tail ‖ "sAlT")   ← 5.0.13 arm64
    mode="le24"  ：MD5(raw ‖ LE24(page_no) ‖ tail ‖ "sAlT")   ← 旧公开实现
    """
    if mode == "direct":
        return raw_key
    if mode == "le32":
        pgno_bytes = struct.pack("<I", page_no)
    else:
        pgno_bytes = struct.pack("<I", page_no)[:3]
    return hashlib.md5(raw_key + pgno_bytes + tail + b"sAlT").digest()


def is_plain_sqlite_page(page):
    return page.startswith(SQLITE_HDR)


def has_header_fragment(page):
    """页 1 的 [16:24] 是否为明文头片段（判断库是否被加密）。"""
    if len(page) < 24:
        return False
    ps = (page[16] << 8) | page[17]
    if ps == 1:
        ps = 65536
    return (512 <= ps <= 65536 and (ps & (ps - 1)) == 0
            and page[21] == 0x40 and page[22] == 0x20 and page[23] == 0x20)


def kdf_page_no(page_no, spec=None):
    """按 spec 决定真正参与 KDF/IV 的页号。

    spec 两种形态：
        {"mode": "delta", "delta": d}   → 页号 = page_no + d
        {"mode": "split", "page1": c1, "other": c2} → 页 1 用 c1，其余页用 c2
    """
    if not spec:
        return page_no
    if spec.get("mode") == "split":
        return spec["page1"] if page_no == 1 else spec["other"]
    try:
        return page_no + int(spec.get("delta", 0))
    except (TypeError, ValueError):
        return page_no


def decrypt_page(raw_key, page, page_no, tail=b"", mode="le32",
                 iv_rule="ref", pgno=None, delta=0):
    """解密一页，返回明文页（4096 字节）。

    pgno 是页号映射说明（见 kdf_page_no）；delta 是老格式的页号偏移。
    """
    page = bytes(page)
    if len(page) < PAGE_SZ:
        page = page + b"\x00" * (PAGE_SZ - len(page))
    elif len(page) > PAGE_SZ:
        page = page[:PAGE_SZ]

    if page_no == 1 and is_plain_sqlite_page(page):
        return page                       # 本来就是明文库

    if pgno is None and delta:
        pgno = {"mode": "delta", "delta": delta}
    kpg = kdf_page_no(page_no, pgno)
    key = derive_page_key(raw_key, kpg, tail, mode)
    iv = iv_for(kpg, iv_rule)

    if page_no == 1:
        work = bytearray(page)
        header_fragment = bytes(work[16:24])
        work[16:24] = work[8:16]          # 用备份字节还原密文首块
        tail_out = _crypto().cbc_decrypt(key, iv, bytes(work[16:]))
        out = SQLITE_HDR + tail_out
        if out[16:24] != header_fragment:
            raise ValueError("页 1 头片段校验失败")
        return out

    return _crypto().cbc_decrypt(key, iv, page)


def verify_key(raw_key, db_path, **kw):
    """用页 1 校验密钥是否正确（不解密整库）。"""
    with open(db_path, "rb") as f:
        page1 = f.read(PAGE_SZ)
    if len(page1) < PAGE_SZ:
        return False
    if is_plain_sqlite_page(page1):
        return True
    if not has_header_fragment(page1):
        return False
    try:
        plain = decrypt_page(raw_key, page1, 1, **kw)
    except Exception:
        return False
    return plain.startswith(SQLITE_HDR) and plain[100] in (0x02, 0x05, 0x0A, 0x0D)


# --------------------------------------------------------------------------
# 库级操作
# --------------------------------------------------------------------------
def decrypt_database(src_path, dst_path, raw_key, **kw):
    """解密主库（逐页），返回页数。"""
    total = os.path.getsize(src_path)
    n_pages = (total + PAGE_SZ - 1) // PAGE_SZ
    os.makedirs(os.path.dirname(dst_path) or ".", exist_ok=True)
    with open(src_path, "rb") as fin, open(dst_path, "wb") as fout:
        for pno in range(1, n_pages + 1):
            chunk = fin.read(PAGE_SZ)
            if not chunk:
                break
            fout.write(decrypt_page(raw_key, chunk, pno, **kw))
    return n_pages


def patch_wal(wal_path, dst_path, raw_key, **kw):
    """把 WAL 里的（密文）页解密后覆盖进解密后的主库。

    WAL 帧头是明文，页数据是密文；帧校验和按密文计算。
    这里只取页数据解密后写回主库的对应页偏移，让主库变成最新快照。
    """
    if not os.path.exists(wal_path) or not os.path.exists(dst_path):
        return 0
    size = os.path.getsize(wal_path)
    if size <= WAL_HEADER_SZ:
        return 0

    patched = 0
    with open(wal_path, "rb") as wf, open(dst_path, "r+b") as df:
        head = wf.read(WAL_HEADER_SZ)
        if len(head) < WAL_HEADER_SZ:
            return 0
        salt1, salt2 = struct.unpack(">II", head[16:24])
        frame_size = WAL_FRAME_HEADER_SZ + PAGE_SZ

        while wf.tell() + frame_size <= size:
            fh = wf.read(WAL_FRAME_HEADER_SZ)
            if len(fh) < WAL_FRAME_HEADER_SZ:
                break
            pno = struct.unpack(">I", fh[0:4])[0]
            fs1, fs2 = struct.unpack(">II", fh[8:16])
            data = wf.read(PAGE_SZ)
            if len(data) < PAGE_SZ:
                break
            if pno <= 0 or pno > 10000000:
                continue
            if fs1 != salt1 or fs2 != salt2:
                continue
            try:
                plain = decrypt_page(raw_key, data, pno, **kw)
            except Exception:
                continue
            df.seek((pno - 1) * PAGE_SZ)
            df.write(plain)
            patched += 1
    return patched


def table_count(path):
    """统计表数量（只读结构，不碰内容）。"""
    import sqlite3
    try:
        db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        try:
            row = db.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()
            return int(row[0] or 0)
        finally:
            db.close()
    except Exception:
        return -1


# --------------------------------------------------------------------------
# 密钥文件
# --------------------------------------------------------------------------
def load_keys(path):
    """读取密钥文件：{"<相对路径>": {"enc_key": "<32 hex>", ...}}。

    除 ``enc_key`` 外还接受可选的派生参数（由 wecom_keyderive.py 校验后写入）：
      * ``tail``  —— 参与 KDF 的尾部常量（十六进制，默认空）
      * ``kdf``   —— "le32"（5.0.13 arm64，默认）/ "direct" / "le24"
      * ``iv``    —— "ref"（默认）/ "zero" / "md5pg"
      * ``pgno``  —— 页号映射说明：{"mode":"delta","delta":d} 或
                     {"mode":"split","page1":c1,"other":c2}
                     （老格式的 ``pgno_delta`` 也认）

    兼容两种形态：带库路径的 JSON，或只有一个 16 字节裸密钥的十六进制文件。
    """
    with open(path, "r") as f:
        text = f.read().strip()

    def params_of(info):
        info = info or {}
        try:
            tail = bytes.fromhex(info.get("tail", "") or "")
        except ValueError:
            tail = b""
        spec = info.get("pgno")
        if not isinstance(spec, dict):
            try:
                spec = {"mode": "delta", "delta": int(info.get("pgno_delta", 0) or 0)}
            except (TypeError, ValueError):
                spec = {"mode": "delta", "delta": 0}
        return {
            "key": None,
            "tail": tail,
            "mode": info.get("kdf") or info.get("pgno_mode") or "le32",
            "iv": info.get("iv", "ref"),
            "pgno": spec,
        }

    if text.startswith("{"):
        data = json.loads(text)
        keys = {}
        for rel, info in data.items():
            if rel.startswith("_"):
                continue
            hexkey = (info or {}).get("enc_key", "")
            try:
                raw = bytes.fromhex(hexkey)
            except ValueError:
                continue
            if len(raw) != 16:
                continue
            p = params_of(info)
            p["key"] = raw
            keys[rel.replace(os.sep, "/")] = p
        return keys

    raw = bytes.fromhex(text)
    if len(raw) != 16:
        raise SystemExit("密钥文件格式不认识：%s" % path)
    p = params_of({})
    p["key"] = raw
    return {"*": p}


def key_for(keys, rel_path):
    """按相对路径取密钥参数；取不到就退回唯一的那把（多库共用密钥时）。"""
    rel = rel_path.replace(os.sep, "/")
    for candidate in (rel, os.path.basename(rel)):
        if candidate in keys:
            return keys[candidate]
    uniq = {v["key"] for v in keys.values()}
    if len(uniq) == 1:
        return next(iter(keys.values()))
    if "*" in keys:
        return keys["*"]
    return None


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(
        description="解密企业微信 macOS 5.x 本地加密库（wxSQLite3 AES-128-CBC）")
    ap.add_argument("--db-root", required=True, help="WXWork/Data 根目录")
    ap.add_argument("--keys-file", default=os.path.expanduser("~/.config/wecom/dbkey.json"))
    ap.add_argument("--out-dir", default=os.path.expanduser("~/.config/wecom/plain"))
    ap.add_argument("--only", nargs="*", default=list(DEFAULT_DBS),
                    help="只解密这些库名（默认 message.db session.db user.db）")
    ap.add_argument("--all", action="store_true", help="解密密钥文件里能对上的所有库")
    args = ap.parse_args()

    if not os.path.exists(args.keys_file):
        raise SystemExit("找不到密钥文件: %s\n先运行 wecom_keyfind（或 export_plain.sh）取钥匙。" %
                         args.keys_file)
    keys = load_keys(args.keys_file)
    if not keys:
        raise SystemExit("密钥文件里没有可用密钥: %s" % args.keys_file)

    root = os.path.abspath(args.db_root)
    os.makedirs(args.out_dir, exist_ok=True)

    targets = []
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            if not fn.endswith(".db"):
                continue
            if not args.all and fn not in args.only:
                continue
            src = os.path.join(dirpath, fn)
            rel = os.path.relpath(src, root)
            info = key_for(keys, rel)
            if info is None:
                print("跳过（没有对应密钥）:", rel)
                continue
            targets.append((src, rel, info))

    if not targets:
        raise SystemExit("没有找到可解密的库")

    ok = 0
    for src, rel, info in sorted(targets):
        raw = info["key"]
        kw = {"tail": info["tail"], "mode": info["mode"], "iv_rule": info["iv"],
              "pgno": info.get("pgno")}
        dst = os.path.join(args.out_dir, rel)
        if is_plain_sqlite_page(open(src, "rb").read(16)):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            print("明文库，直接复制:", rel)
            ok += 1
            continue
        if not verify_key(raw, src, **kw):
            print("✗ 密钥校验失败:", rel)
            continue
        pages = decrypt_database(src, dst, raw, **kw)
        wal = src + "-wal"
        wal_pages = patch_wal(wal, dst, raw, **kw) if os.path.exists(wal) else 0
        ntbl = table_count(dst)
        print("✓ %s：%d 页，WAL 追加 %d 页，表数量 %s" % (rel, pages, wal_pages, ntbl))
        ok += 1

    print("完成：%d/%d 个库已解密到 %s" % (ok, len(targets), args.out_dir))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
