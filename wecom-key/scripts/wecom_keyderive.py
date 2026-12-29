#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
用抓到/扫到的候选，推出每个业务库真正的解密密钥，并落盘到 dbkey.json。

输入
----
* 候选文件（JSONL），支持这些来源：
    {"kind":"rawkey","pgno":N,"raw":"<32 hex>","raw2":"<32 hex>",…} ← keycap 断点抓的
    {"kind":"ctx","key":"<32 hex>"}                                  ← 内存里扫到的 cipher ctx
    {"kind":"desc","key_len":n,"raw":"…"}                            ← 内存里扫到的 codec 描述符
    {"a":A,"b":B,"raw":"<32 hex>"}                                   ← 旧版 keycap 格式
* 企业微信本地业务库目录（加密的 .db）

算法（5.0.13 arm64 主二进制逆向确认，见 wecom_keycap.py 注释）
----------------------------------------------------------
    page_key = MD5(raw16 ‖ LE32(pgno) ‖ "sAlT")
    IV       = MD5( 4×LE32(LCG(52774,40692,3791,2147483399, pgno+1)) )

页 1 的磁盘布局（已核对）：
    [0:8]    文件标识（常量）
    [8:16]   密文首块的前 8 字节
    [16:24]  **明文**头片段（page_size / 版本号 / payload 比例）
    [24:32]  密文首块的后 8 字节
    [32:]    其余密文
解法：把 [8:16] 的备份写回 [16:24] 凑出完整首块，对 [16:4096]（4080 字节 = 255 块）
做 CBC 解密，再把 "SQLite format 3\\0" 拼回去。

页号（pgno）的语义还没最终确认，所以对每个库都试一整族假设，每族都拿
「页 1 头片段 + 页 1 b-tree 头 + 页 2 b-tree 头」三重校验：
    delta : pgno(N) = N + delta              （线性，delta ∈ {-2,-1,0,1,2}）
    split : pgno(1) = c1，其余页 = c2       （页 1 特殊，c1/c2 取自抓到的页号集合）

**密钥不会打印到终端**，只写本地文件。

用法：
    python3 wecom_keyderive.py --captures /tmp/cands.json \
                               --db-root "<WXWork/Data>" \
                               --out ~/.config/wecom/dbkey.json
"""

import argparse
import hashlib
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from decrypt_db import (                                    # noqa: E402
    PAGE_SZ, SQLITE_HDR, generate_iv, is_plain_sqlite_page,
    has_header_fragment, _crypto,
)

BTREE_TYPES = (0x02, 0x05, 0x0A, 0x0D)
IV_NAMES = ("ref", "zero", "md5_pgno")
DELTAS = (-2, -1, 0, 1, 2)
WAL_FRAME_HEADER_SZ = 24
WAL_HEADER_SZ = 32


# --------------------------------------------------------------------------
# 候选
# --------------------------------------------------------------------------
def load_candidates(path):
    """读候选文件 → (候选列表, 抓到的页号集合)

    候选列表元素：{"tag":…, "key": 16 字节, "pgno": 抓到的页号或 None}
    """
    cands = []
    seen = set()
    pgnos = set()

    def add(tag, kb, pgno=None):
        if len(kb) != 16:
            return
        sig = (tag, kb, pgno)
        if sig in seen:
            return
        seen.add(sig)
        cands.append({"tag": tag, "key": kb, "pgno": pgno})

    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue

            pgno = obj.get("pgno")
            if not isinstance(pgno, int):
                pgno = None
            elif pgno <= 1 << 20:
                pgnos.add(pgno)

            if obj.get("kind") == "ctx":
                try:
                    add("ctx", bytes.fromhex(obj["key"]))
                except ValueError:
                    pass
                continue

            if obj.get("kind") == "rawkey":
                for field, tag in (("raw", "rawkey"), ("raw2", "rawkey2")):
                    try:
                        kb = bytes.fromhex(obj.get(field, ""))
                    except ValueError:
                        continue
                    if kb:
                        add(tag, kb, pgno)
                continue

            raw_hex = obj.get("raw", "")
            try:
                raw = bytes.fromhex(raw_hex)
            except ValueError:
                continue
            if not raw:
                continue
            if len(raw) >= 16:
                add("raw16", raw[:16])
                if len(raw) >= 32:
                    add("raw16b", raw[16:32])
            if "a" in obj and len(raw) >= 16:
                add("cap", raw[:16])
    return cands, pgnos


def captured_tails(path):
    """从旧版 keycap 捕获里取出出现过的 B 值（尾部常量候选）。"""
    tails = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if "b" in obj:
                b = int(obj["b"]) & 0xFFFF
                if b not in tails:
                    tails.append(b)
    return tails


# --------------------------------------------------------------------------
# 页密钥 / IV
# --------------------------------------------------------------------------
def iv_for(page_no, rule):
    if rule == "zero":
        return b"\x00" * 16
    if rule == "md5_pgno":
        return hashlib.md5(struct.pack("<I", page_no)).digest()
    return generate_iv(page_no)


def page_key_of(key, page_no, kdf, tail):
    if kdf == "direct":
        return key
    if kdf == "le32":
        return hashlib.md5(key + struct.pack("<I", page_no) + tail + b"sAlT").digest()
    # le24
    return hashlib.md5(
        key + struct.pack("<I", page_no)[:3] + tail + b"sAlT").digest()


def decrypt_block(key, iv, block):
    return _crypto().cbc_decrypt(key, iv, block)


def kdf_pgno(page_no, hyp):
    """按假设算出参与 KDF/IV 的页号。

    二进制里页号是 32 位寄存器值（LE32(x1 & 0xFFFFFFFF)），
    所以负偏移按 32 位回绕，而不是负数。
    """
    kind = hyp[0]
    if kind == "delta":
        v = page_no + hyp[1]
    elif kind == "split":
        v = hyp[1] if page_no == 1 else hyp[2]
    else:
        v = page_no
    return v & 0xFFFFFFFF


# --------------------------------------------------------------------------
# 库与页
# --------------------------------------------------------------------------
def collect_dbs(db_root):
    out = []
    for dirpath, _dirs, files in os.walk(db_root):
        for name in files:
            if not name.endswith(".db"):
                continue
            path = os.path.join(dirpath, name)
            try:
                if os.path.getsize(path) < PAGE_SZ:
                    continue
                with open(path, "rb") as f:
                    head = f.read(PAGE_SZ)
            except OSError:
                continue
            if is_plain_sqlite_page(head) or not has_header_fragment(head):
                continue
            out.append((os.path.relpath(path, db_root), path,
                        os.path.getsize(path) // PAGE_SZ))
    return out


def page1_parts(db_path):
    """页 1 的密文首块 + 明文头片段。"""
    with open(db_path, "rb") as f:
        page = f.read(PAGE_SZ)
    if len(page) < PAGE_SZ:
        return None, None
    work = bytearray(page)
    frag = bytes(work[16:24])
    work[16:24] = work[8:16]        # 用备份字节还原密文首块
    return bytes(work[16:32]), frag


def quick_page1(block, frag, key, iv):
    """只解 1 个 AES 块：首块明文前 8 字节必须等于头片段。

    CBC 解密首块的输出已经是 P0 = D(C0) ⊕ IV，直接比就行，不用再异或 IV。
    """
    try:
        plain = decrypt_block(key, iv, block)
    except Exception:
        return False
    return plain[:8] == frag


def full_page1(db_path, key, iv):
    """整页解出来再核对（顺带确认 b-tree 类型）。"""
    with open(db_path, "rb") as f:
        page = f.read(PAGE_SZ)
    if len(page) < PAGE_SZ:
        return None
    work = bytearray(page)
    frag = bytes(work[16:24])
    work[16:24] = work[8:16]
    try:
        tail = decrypt_block(key, iv, bytes(work[16:]))
    except Exception:
        return None
    out = SQLITE_HDR + tail
    if out[16:24] != frag:
        return None
    return out


def try_page_n(db_path, page_no, key, iv):
    """解第 N 页（N>1，整页都是密文），校验 b-tree 页头自洽。"""
    with open(db_path, "rb") as f:
        f.seek((page_no - 1) * PAGE_SZ)
        page = f.read(PAGE_SZ)
    if len(page) < PAGE_SZ:
        return None
    try:
        plain = decrypt_block(key, iv, page)
    except Exception:
        return None
    if not plain or plain[0] not in BTREE_TYPES:
        return None
    hdr = 12 if plain[0] in (0x02, 0x05) else 8
    ncell = int.from_bytes(plain[3:5], "big")
    if ncell > 2000 or hdr + 2 * ncell > PAGE_SZ:
        return None
    for i in range(ncell):
        off = int.from_bytes(plain[hdr + 2 * i: hdr + 2 * i + 2], "big")
        if off >= PAGE_SZ:
            return None
    return plain


# --------------------------------------------------------------------------
# WAL 复核（帧头里的页号是明文，可独立验证页号假设）
# --------------------------------------------------------------------------
def wal_check(wal_path, raw, kdf, tail, ivname, hyp):
    """用 WAL 里的帧验证密钥与页号假设。返回 (通过帧数, 总帧数)。"""
    if not os.path.exists(wal_path):
        return (0, 0)
    size = os.path.getsize(wal_path)
    if size <= WAL_HEADER_SZ:
        return (0, 0)
    ok = 0
    total = 0
    frame_size = WAL_FRAME_HEADER_SZ + PAGE_SZ
    with open(wal_path, "rb") as wf:
        wf.seek(WAL_HEADER_SZ)
        while wf.tell() + frame_size <= size:
            fh = wf.read(WAL_FRAME_HEADER_SZ)
            if len(fh) < WAL_FRAME_HEADER_SZ:
                break
            pno = struct.unpack(">I", fh[0:4])[0]
            data = wf.read(PAGE_SZ)
            if len(data) < PAGE_SZ:
                break
            total += 1
            if pno <= 0 or pno > 10 ** 7:
                continue
            kpg = kdf_pgno(pno, hyp)
            key = page_key_of(raw, kpg, kdf, tail)
            iv = iv_for(kpg, ivname)
            # 两种可能的 WAL 帧布局：整页密文 / 和文件一样首块被拆开
            plain = None
            try:
                cand = decrypt_block(key, iv, data)
                if pno == 1 and cand[:16] == SQLITE_HDR:
                    plain = cand
                elif pno > 1 and cand[0] in BTREE_TYPES:
                    plain = cand
            except Exception:
                plain = None
            if plain is None:
                try:
                    work = bytearray(data)
                    frag = bytes(work[16:24])
                    work[16:24] = work[8:16]
                    cand = SQLITE_HDR + decrypt_block(key, iv, bytes(work[16:]))
                    if pno == 1 and cand[16:24] == frag:
                        plain = cand
                    elif pno > 1 and cand[0] in BTREE_TYPES:
                        plain = cand
                except Exception:
                    plain = None
            if plain is not None:
                ok += 1
    return (ok, total)


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def build_hypotheses(observed_pgnos):
    """页号假设族。"""
    hyps = [("delta", d) for d in DELTAS]
    consts = sorted(set(observed_pgnos) | {0, 1, 2})
    if len(consts) > 6:                       # 太多就只留最小的几个
        consts = sorted(set(list(consts)[:3]) | {0, 1, 2})
    for c1 in consts:
        for c2 in consts:
            hyps.append(("split", c1, c2))
    return hyps


def solve_db(path, cands, hyps, tails):
    """对单个库找出一组能用的 (候选, kdf, tail, iv, 页号假设)。"""
    block, frag = page1_parts(path)
    if block is None:
        return None, {"block": False, "page1": 0, "tried": 0}

    stats = {"block": False, "page1": 0, "tried": 0}

    def check_page1(key, iv):
        if not quick_page1(block, frag, key, iv):
            return False
        plain = full_page1(path, key, iv)
        return plain is not None and plain[100] in BTREE_TYPES

    for cand in cands:
        kb = cand["key"]
        for kdf, tail in (("le32", b""),) + tuple(
                [("direct", b"")] +
                [("le24", struct.pack("<H", b)) for b in tails] +
                [("le24", b"")]):
            for hyp in hyps:
                stats["tried"] += 1
                kpg1 = kdf_pgno(1, hyp)
                for ivname in IV_NAMES:
                    key = page_key_of(kb, kpg1, kdf, tail)
                    iv = iv_for(kpg1, ivname)
                    if not quick_page1(block, frag, key, iv):
                        continue
                    stats["block"] = True
                    if not check_page1(key, iv):
                        continue
                    stats["page1"] += 1
                    # 页 2 也要能解出来，才算这套页号假设站得住
                    kpg2 = kdf_pgno(2, hyp)
                    key2 = page_key_of(kb, kpg2, kdf, tail)
                    iv2 = iv_for(kpg2, ivname)
                    plain2 = try_page_n(path, 2, key2, iv2)
                    if plain2 is None:
                        continue
                    return ({"key": kb, "kdf": kdf, "tail": tail,
                             "iv": ivname, "hyp": hyp}, stats)
    return None, stats


def main():
    ap = argparse.ArgumentParser(description="推导企业微信业务库密钥")
    ap.add_argument("--captures", required=True, help="候选文件（JSONL）")
    ap.add_argument("--db-root", required=True, help="WXWork/Data 目录")
    ap.add_argument("--out", default=os.path.expanduser("~/.config/wecom/dbkey.json"))
    args = ap.parse_args()

    cands, pgnos = load_candidates(args.captures)
    tails = captured_tails(args.captures)
    dbs = collect_dbs(args.db_root)
    if not cands:
        raise SystemExit("候选文件里没有可用候选。")
    if not dbs:
        raise SystemExit("在 %s 下没找到加密的业务库。" % args.db_root)

    uniq = len({c["key"] for c in cands})
    print("候选 %d 条（独立密钥 %d 把），抓到的页号集合 %s，加密库 %d 个"
          % (len(cands), uniq, sorted(pgnos)[:12] or "（空）", len(dbs)))

    hyps = build_hypotheses(pgnos)

    results = {}
    for rel, path, npages in dbs:
        sol, stats = solve_db(path, cands, hyps, tails)
        if sol is None:
            if not stats["block"]:
                why = "连页 1 首块都没解出来 → 密钥候选对不上"
            elif not stats["page1"]:
                why = "首块对上了但整页校验不过 → 页号/布局还差一点"
            else:
                why = "页 1 过了但页 2 过不了 → 页号假设不对"
            print("  ✗ %s：%s（试了 %d 组假设）" % (rel, why, stats["tried"]))
            continue
        results[rel] = sol
        print("  ✓ %s：kdf=%s tail=%s iv=%s 页号=%s"
              % (rel, sol["kdf"], sol["tail"].hex() or "-", sol["iv"],
                 describe_hyp(sol["hyp"])))

    if not results:
        print("\n没能推出任何库的密钥。")
        return 1

    # 复核：连解前几页 + 用 WAL 帧独立验证
    print("\n复核（连解前几页 / WAL 帧）:")
    bad = []
    for rel, path, npages in dbs:
        sol = results.get(rel)
        if not sol:
            continue
        hyp = sol["hyp"]
        ok = 0
        for pgno in range(1, min(npages, 5) + 1):
            kpg = kdf_pgno(pgno, hyp)
            key = page_key_of(sol["key"], kpg, sol["kdf"], sol["tail"])
            iv = iv_for(kpg, sol["iv"])
            if pgno == 1:
                plain = full_page1(path, key, iv)
            else:
                plain = try_page_n(path, pgno, key, iv)
            if plain is None:
                break
            ok += 1
        wok, wtotal = wal_check(path + "-wal", sol["key"], sol["kdf"],
                                 sol["tail"], sol["iv"], hyp)
        print("  %-58s 主库 %d/%d 页通过，WAL %d/%d 帧通过"
              % (rel, ok, min(npages, 5), wok, wtotal))
        if ok < min(npages, 5):
            bad.append(rel)

    out = {
        "_format": "wxSQLite3 AES-128-CBC (5.0.13 arm64)",
        "_db_root": args.db_root,
    }
    for rel, sol in results.items():
        out[rel] = {
            "enc_key": sol["key"].hex(),
            "kdf": sol["kdf"],
            "tail": sol["tail"].hex(),
            "iv": sol["iv"],
            "pgno": hyp_to_spec(sol["hyp"]),
        }
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=False)
    os.chmod(args.out, 0o600)

    print("\n写出 %s（%d/%d 个库拿到密钥，权限 600，密钥不在终端显示）"
          % (args.out, len(results), len(dbs)))
    if bad:
        print("⚠️ 这些库复核未通过:", ", ".join(bad))
    return 0


def describe_hyp(hyp):
    if hyp[0] == "delta":
        return "N%+d" % hyp[1]
    return "页1=%d/其余=%d" % (hyp[1], hyp[2])


def hyp_to_spec(hyp):
    if hyp[0] == "delta":
        return {"mode": "delta", "delta": hyp[1]}
    return {"mode": "split", "page1": hyp[1], "other": hyp[2]}


if __name__ == "__main__":
    sys.exit(main())
