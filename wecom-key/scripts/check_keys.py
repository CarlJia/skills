#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""校验企业微信本地库密钥是否可用（绝不打印密钥字节）。

做两件事：
1) 候选密钥文件（capture_key.sh 生成的 cap.json，JSONL）里的每把密钥，
   对每个账号的 message.db 做页 1/2 页头自洽校验（wecomdb.probe_db）；
2) 若 dbkey.json（wecom_keyderive.py 产物）里有按库条目，按条目参数逐库校验
   （decrypt_db.verify_key）。

输出只有「账号/库是否可解开」以及命中的候选序号，密钥全程只在内存里。

退出码：0 = 至少一个账号/库校验通过；1 = 全部校验失败；2 = 环境或输入有问题。
"""

import argparse
import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import decrypt_db                                            # noqa: E402
import wecomdb                                               # noqa: E402

DEFAULT_DATA_ROOT = ("/Users/leo/Library/Containers/com.tencent.WeWorkMac/Data/"
                     "Library/Application Support/WXWork/Data")
DEFAULT_KEY_FILE = os.path.expanduser("~/.config/wecom/cap.json")
DEFAULT_DBKEY_FILE = os.path.expanduser("~/.config/wecom/dbkey.json")


def discover_accounts(data_root):
    """找出所有含 Data/message.db 的账号目录名。"""
    out = []
    for d in sorted(glob.glob(os.path.join(data_root, "*"))):
        if os.path.isfile(os.path.join(d, "Data", "message.db")):
            out.append(os.path.basename(d))
    return out


def check_candidates(key_file, data_root, accounts):
    """返回 (通过账号数, 未通过账号列表)。"""
    if not os.path.exists(key_file):
        print("候选密钥文件不存在：%s" % key_file)
        return 0, list(accounts)
    try:
        keys = wecomdb.load_keys(key_file)
    except Exception as e:                       # noqa: BLE001
        print("候选密钥文件读取失败：%s" % e)
        return 0, list(accounts)

    print("候选密钥：%d 把（来源 %s）" % (len(keys), key_file))
    if not keys:
        return 0, list(accounts)

    matched = 0
    unmatched = []
    for acc in accounts:
        db = os.path.join(data_root, acc, "Data", "message.db")
        hit = None
        for i, key in enumerate(keys, 1):
            if wecomdb.probe_db(key, db):
                hit = i
                break
        if hit is None:
            unmatched.append(acc)
            print("  ✗ 账号 %s：候选都不匹配" % acc)
        else:
            matched += 1
            print("  ✓ 账号 %s：可解开（命中候选 #%d）" % (acc, hit))
    return matched, unmatched


def check_dbkey(dbkey_file, data_root):
    """校验 dbkey.json 的按库条目。返回 True / False / None（无条目或不存在）。"""
    if not os.path.exists(dbkey_file):
        return None
    try:
        keys = decrypt_db.load_keys(dbkey_file)
    except Exception as e:                       # noqa: BLE001
        print("dbkey.json 读取失败：%s" % e)
        return False
    if not keys:
        print("dbkey.json 里没有按库条目（仅元数据）")
        return None

    ok = 0
    for rel, info in sorted(keys.items()):
        src = rel if os.path.isabs(rel) else os.path.join(data_root, rel)
        if not os.path.exists(src):
            base = os.path.basename(rel)
            cands = glob.glob(os.path.join(data_root, "*", "Data", base))
            if not cands:
                print("  - %s：找不到库文件，跳过" % rel)
                continue
            src = cands[0]
        kw = {"tail": info["tail"], "mode": info["mode"],
              "iv_rule": info["iv"], "pgno": info.get("pgno")}
        if decrypt_db.verify_key(info["key"], src, **kw):
            ok += 1
            print("  ✓ %s：密钥校验通过" % rel)
        else:
            print("  ✗ %s：密钥校验失败" % rel)
    return ok > 0


def main():
    ap = argparse.ArgumentParser(description="校验企业微信本地库密钥（不打印密钥）")
    ap.add_argument("--data-root", default=DEFAULT_DATA_ROOT,
                    help="WXWork/Data 根目录")
    ap.add_argument("--key-file", default=DEFAULT_KEY_FILE,
                    help="候选密钥文件（cap.json）")
    ap.add_argument("--dbkey-file", default=DEFAULT_DBKEY_FILE,
                    help="推导后的密钥文件（dbkey.json）")
    ap.add_argument("--account", default=None, help="只检查某个账号")
    args = ap.parse_args()

    if not os.path.isdir(args.data_root):
        print("找不到企业微信数据目录：%s" % args.data_root)
        return 2

    accounts = discover_accounts(args.data_root)
    if args.account:
        if args.account in accounts:
            accounts = [args.account]
        else:
            print("数据目录里没有账号 %s（现有：%s）"
                  % (args.account, ", ".join(accounts) or "无"))
            return 2
    if not accounts:
        print("在 %s 下没有发现任何账号（缺 Data/message.db）" % args.data_root)
        return 2

    print("账号 %d 个：%s" % (len(accounts), ", ".join(accounts)))
    print("\n[1/2] 候选密钥 × 账号校验：")
    matched, unmatched = check_candidates(args.key_file, args.data_root, accounts)

    print("\n[2/2] dbkey.json 按库条目校验：")
    db_ok = check_dbkey(args.dbkey_file, args.data_root)

    passed = matched > 0 or db_ok is True
    print("\n结果：%d/%d 个账号可用%s"
          % (matched, len(accounts),
             ("；未通过：" + ", ".join(unmatched)) if unmatched else ""))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
