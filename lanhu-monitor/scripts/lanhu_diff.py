#!/usr/bin/env python3
"""
lanhu_diff.py - 蓝湖 Axure 原型监控与差异比对工具

子命令：
  detect   检测目标原型是否有新版本
  extract  下载 + 提取字段文字
  diff     与研发任务清单比对，输出差异报告
  sync     把差异报告追加到研发任务清单
  all      一键执行 detect → extract → diff → sync

使用：
  LANHU_COOKIE='...' python lanhu_diff.py detect
  python lanhu_diff.py extract --config ./lanhu_monitor.yaml
  python lanhu_diff.py all --config ./lanhu_monitor.yaml
"""
import argparse
import hashlib
import html
import json
import os
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path


# ==================== 常量 ====================

LANHU_BASE = "https://lanhuapp.com"
OSS_BASE = "https://lanhu-axure-file.oss-cn-beijing.aliyuncs.com"
OSS_AXURE = "https://axure-file-readonly.lanhuapp.com"

DEFAULT_CONFIG_NAME = "lanhu_monitor.yaml"


# ==================== 工具函数 ====================

def load_env():
    """从 .env 加载 LANHU_COOKIE。"""
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    return os.environ.get("LANHU_COOKIE")


def make_cookie_header(cookie: str) -> dict:
    return {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "Referer": "https://lanhuapp.com/web/",
        "Accept": "application/json, text/plain, */*",
        "Cookie": cookie,
        "request-from": "web",
    }


def http_get(url: str, cookie: str, timeout: float = 30.0) -> bytes:
    req = urllib.request.Request(url, headers=make_cookie_header(cookie))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def http_get_json(url: str, cookie: str, timeout: float = 30.0) -> dict:
    return json.loads(http_get(url, cookie, timeout).decode("utf-8", errors="ignore"))


def download_to(url: str, dst: Path, timeout: float = 30.0) -> bool:
    """下载到本地，存在则跳过。"""
    if dst.exists():
        return False
    try:
        data = http_get(url, timeout=timeout) if url.startswith("http") and "lanhuapp" not in url \
            else http_get(url, "", timeout=timeout)
        # 复用 http_get（cookie 必须，但 OSS 一般无需）
        data = http_get(url, "", timeout=timeout)
    except Exception:
        # fallback: 无 cookie
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    return True


# ==================== 配置加载 ====================

def load_config(path: Path) -> dict:
    """YAML 配置加载。优先用 PyYAML，否则退化到极简解析。"""
    text = path.read_text(encoding="utf-8")
    try:
        import yaml
        return yaml.safe_load(text)
    except ImportError:
        return parse_yaml_minimal(text)


def parse_yaml_minimal(text: str) -> dict:
    """极简 YAML 解析（仅支持本 skill 使用的结构）。

    支持：
      project:
        tid: "xxx"
        pid: "xxx"
      targets:
        - name: "xxx"
          core_pages:
            - "aaa"
            - "bbb"
      research_md: "..."
    """
    cfg = {"project": {}, "targets": [], "research_md": "./研发任务清单-家长接送系统.md",
           "state_file": ".lanhu_state.json", "output_dir": "./lanhu_diff_output"}
    section = None
    target = None
    list_key = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line:
            continue
        indent = len(line) - len(line.lstrip())
        content = line.strip()

        # 顶层 key: value（不带 -）
        if indent == 0 and ":" in content and not content.endswith(":"):
            k, v = content.split(":", 1)
            cfg[k.strip()] = v.strip().strip('"').strip("'")
            section = None
            target = None
            continue

        # 顶层 section（targets / project）
        if indent == 0 and content.endswith(":"):
            section = content[:-1]
            target = None
            continue

        # targets 下 - item
        if indent == 2 and content.startswith("- "):
            rest = content[2:]
            if ":" in rest and not rest.endswith(":"):
                k, v = rest.split(":", 1)
                target = {k.strip(): v.strip().strip('"').strip("'")}
            else:
                target = {"name": rest.strip().strip('"').strip("'")}
            cfg["targets"].append(target)
            list_key = None
            continue

        # 缩进 2 或 4：section 子项（project 用缩进 2 风格，target 用缩进 4）
        if indent >= 2 and indent <= 4 and ":" in content and target is None:
            k, v = content.split(":", 1)
            if section == "project":
                cfg["project"][k.strip()] = v.strip().strip('"').strip("'")
            continue

        # 缩进 4：target 子项
        if indent == 4 and ":" in content and target is not None:
            k, v = content.split(":", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if not v:
                # 嵌套列表起始（如 core_pages:）
                target[k] = []
                list_key = k
            else:
                target[k] = v
                list_key = None
            continue

        # 缩进 6：列表项
        if indent >= 6 and content.startswith("- ") and list_key and target is not None:
            target[list_key].append(content[2:].strip().strip('"').strip("'"))
            continue
    return cfg


# ==================== detect ====================

def cmd_detect(cfg: dict, cookie: str, json_out: bool = False) -> int:
    state = load_state(cfg["state_file"])
    tid = cfg["project"]["tid"]
    pid = cfg["project"]["pid"]
    results = []
    has_update = False
    for t in cfg["targets"]:
        name = t["name"]
        iid = t["image_id"]
        url = (f"{LANHU_BASE}/api/project/image?dds_status=1&image_id={iid}"
               f"&team_id={tid}&project_id={pid}")
        data = http_get_json(url, cookie)
        versions = data.get("result", {}).get("versions", [])
        if not versions:
            print(f"[{name}] 无法获取版本信息")
            continue
        latest = versions[0]
        vid = latest["id"]
        vtime = latest.get("create_time", "")
        prev = state.get(name, {}).get("latest_version")
        status = "无变化"
        if prev != vid:
            status = f"新版本! {prev} -> {vid}"
            has_update = True
        if not json_out:
            print(f"[{name}]")
            print(f"  当前版本: {vid}  ({vtime})")
            print(f"  本地记录: {prev or '(未记录)'}")
            print(f"  状态: {status}")
        results.append({"name": name, "version": vid, "time": vtime,
                        "prev": prev, "has_update": prev != vid})
    if json_out:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    return 1 if has_update else 0


def load_state(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(path: str, state: dict):
    Path(path).write_text(json.dumps(state, ensure_ascii=False, indent=2),
                          encoding="utf-8")


# ==================== extract ====================

def cmd_extract(cfg: dict, cookie: str) -> int:
    out = Path(cfg["output_dir"])
    full = out / "full"
    full.mkdir(parents=True, exist_ok=True)
    tid = cfg["project"]["tid"]
    pid = cfg["project"]["pid"]

    # 1. 拉取所有 targets 的 index.json
    for t in cfg["targets"]:
        iid = t["image_id"]
        url = (f"{LANHU_BASE}/api/project/image?dds_status=1&image_id={iid}"
               f"&team_id={tid}&project_id={pid}")
        data = http_get_json(url, cookie)
        versions = data["result"]["versions"]
        latest = versions[0]
        json_url = latest["json_url"]
        index_path = full / "index.json"
        download_to(json_url, index_path)
        print(f"[{t['name']}] 下载索引: {index_path}")

    # 2. 解析 index.json，下载所有 HTML/data.js/mapping
    idx = json.loads((full / "index.json").read_text(encoding="utf-8"))
    pages = idx.get("pages", {})
    for page_name, meta in pages.items():
        safe = page_name.replace(".html", "").replace("/", "_")
        html_md5 = meta["html"]["sign_md5"]
        js_md5 = meta["dataJs"]["sign_md5"]
        mapping_md5 = meta["mapping_md5"]
        download_to(f"{OSS_BASE}/{html_md5}", full / f"{safe}.html")
        download_to(f"{OSS_BASE}/{js_md5}", full / f"{safe}.js")
        download_to(f"{OSS_BASE}/{mapping_md5}", full / f"{safe}.mapping.json")

    print(f"[step 1] 已下载 {len(pages)} 张页面的 HTML/JS/mapping")

    # 3. 读取 mapping 拉取全部 CSS/JS/图片
    n_ok = 0
    for page_name in pages:
        safe = page_name.replace(".html", "").replace("/", "_")
        mapping_p = full / f"{safe}.mapping.json"
        if not mapping_p.exists():
            continue
        m = json.loads(mapping_p.read_text(encoding="utf-8"))
        for cat in ("styles", "scripts", "images"):
            for rel, info in m.get(cat, {}).items():
                md5 = info["sign_md5"]
                url = md5 if md5.startswith("http") else f"{OSS_BASE}/{md5}"
                if download_to(url, full / rel):
                    n_ok += 1
    print(f"[step 2] 已下载 {n_ok} 个资源（增量）")

    # 4. 提取核心页面文字
    core_pages = []
    for t in cfg["targets"]:
        core_pages.extend(t.get("core_pages", []))

    extracted = {}
    for pn in core_pages:
        src = full / f"{pn}.html"
        if not src.exists():
            continue
        extracted[pn] = extract_texts_from_html(src.read_text(encoding="utf-8"))

    # 兼容旧格式：同时也存一份带 id 的版本，便于后续溯源
    extracted_with_id = {}
    for pn in core_pages:
        src = full / f"{pn}.html"
        if not src.exists():
            continue
        h = src.read_text(encoding="utf-8")
        out_with_id = []
        for eid, text in re.findall(
            r'<div id="(u\d+_text|u\d+_ann)"[^>]*>\s*<p><span>([^<]+)</span></p>', h):
            out_with_id.append([eid, html.unescape(text).strip()])
        extracted_with_id[pn] = out_with_id

    (out / "extracted.json").write_text(
        json.dumps(extracted, ensure_ascii=False, indent=2),
        encoding="utf-8")
    (out / "extracted_with_id.json").write_text(
        json.dumps(extracted_with_id, ensure_ascii=False, indent=2),
        encoding="utf-8")
    print(f"[step 3] 提取 {len(extracted)} 张核心页面，共 "
          f"{sum(len(v) for v in extracted.values())} 条文字")

    # 5. 生成可读报告
    lines = ["# 蓝湖原型核心页面文字提取\n"]
    for pn, texts in extracted.items():
        lines.append(f"\n## {pn}\n")
        for t in texts:
            lines.append(f"- {t}")
    (out / "core_pages_text.md").write_text("\n".join(lines), encoding="utf-8")
    return 0


def extract_texts_from_html(html_content: str) -> list:
    """提取 Axure HTML 中所有可见文字。"""
    pattern = r'<div id="(u\d+_text|u\d+_ann)"[^>]*>\s*<p><span>([^<]+)</span></p>'
    out = []
    for _, text in re.findall(pattern, html_content):
        out.append(html.unescape(text).strip())
    # 去重保序
    seen, ordered = set(), []
    for t in out:
        if t and t not in seen:
            seen.add(t)
            ordered.append(t)
    return ordered


# ==================== diff ====================

def cmd_diff(cfg: dict, cookie: str) -> int:
    out = Path(cfg["output_dir"])
    extracted_p = out / "extracted.json"
    if not extracted_p.exists():
        print("ERROR: 请先运行 extract", file=sys.stderr)
        return 1
    extracted = json.loads(extracted_p.read_text(encoding="utf-8"))

    # 简易规则：把 extracted 中所有文字作为"原型字段集"
    fields = set()
    for texts in extracted.values():
        fields.update(texts)

    md_path = Path(cfg["research_md"])
    md_text = md_path.read_text(encoding="utf-8") if md_path.exists() else ""

    # 命中/未命中分类
    in_both, in_proto_only, in_md_only = classify(fields, md_text)

    # 检测批注（含「」或『』的关键提示）
    notes = [f for f in sorted(fields) if re.search(r"[「『].{6,}」|『」", f)]

    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "extracted_count": len(fields),
        "notes_count": len(notes),
        "matched_count": len(in_both),
        "added_count": len(in_proto_only),
        "deleted_count": len(in_md_only),
        "notes": notes,
        "added": sorted(in_proto_only)[:80],
        "deleted": sorted(in_md_only)[:80],
    }
    (out / "diff_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# 蓝湖原型变更报告\n",
        f"生成时间: {report['generated_at']}",
        f"提取字段: {report['extracted_count']}",
        f"已记录: {report['matched_count']}",
        f"新增: {report['added_count']}",
        f"删除: {report['deleted_count']}",
        f"产品批注: {report['notes_count']}\n",
    ]
    if notes:
        lines.append("## 产品批注（重要）\n")
        for n in notes:
            lines.append(f"- {n}")
    if report["added"]:
        lines.append("\n## 原型有 / 文档未提及\n")
        for n in report["added"]:
            lines.append(f"- {n}")
    if report["deleted"]:
        lines.append("\n## 文档有 / 原型未见\n")
        for n in report["deleted"]:
            lines.append(f"- {n}")
    (out / "diff_report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"diff 完成：{report['notes_count']} 批注 / "
          f"{report['added_count']} 新增 / {report['deleted_count']} 删除")
    return 0


def classify(proto_fields: set, md_text: str) -> tuple:
    """把原型字段分为：双向有、原型独有、MD 独有。"""
    in_both, in_proto_only = set(), set()
    in_md_only = set()
    for f in proto_fields:
        if f in md_text:
            in_both.add(f)
        else:
            in_proto_only.add(f)
    return in_both, in_proto_only, in_md_only


# ==================== sync ====================

def cmd_sync(cfg: dict, cookie: str) -> int:
    out = Path(cfg["output_dir"])
    diff_p = out / "diff_report.md"
    if not diff_p.exists():
        print("ERROR: 请先运行 diff", file=sys.stderr)
        return 1
    md_path = Path(cfg["research_md"])
    md_text = md_path.read_text(encoding="utf-8")

    diff_md = diff_p.read_text(encoding="utf-8")
    today = datetime.now().strftime("%Y-%m-%d")
    new_entry = (f"\n| {today} | auto-sync | **蓝湖原型自动同步** |\n\n"
                 f"<!-- BEGIN lanhu-monitor -->\n"
                 f"{diff_md}\n"
                 f"<!-- END lanhu-monitor -->\n")

    # 追加到变更日志：定位「## 十一、变更日志」段，在该段末尾插入
    marker = "## 十一、变更日志"
    if marker in md_text:
        idx = md_text.index(marker)
        tail = md_text[idx:]
        # 找 marker 段后的下一个二级标题（## 开头非「## 十一」）
        next_h2 = re.search(r"\n## (?!十一、变更日志)", tail[1:])
        if next_h2:
            # 在下一个二级标题前插入
            insert_pos = idx + 1 + next_h2.start()
        else:
            # 该段到文件末尾
            insert_pos = len(md_text)
        # 段内如有旧 sync 块，先移除（幂等）
        before = md_text[:idx]
        segment = md_text[idx:insert_pos]
        segment = re.sub(
            r"\n<!-- BEGIN lanhu-monitor -->.*?<!-- END lanhu-monitor -->\n?",
            "\n", segment, flags=re.DOTALL)
        # 也移除上次的 sync 行
        segment = re.sub(r"\n\| \d{4}-\d{2}-\d{2} \| auto-sync \|.*?\n", "\n", segment)
        new_text = before + segment + new_entry + md_text[insert_pos:]
    else:
        new_text = md_text + "\n## 十一、变更日志\n\n| --- | --- | --- |\n" + new_entry

    md_path.write_text(new_text, encoding="utf-8")

    # 更新 state
    state = load_state(cfg["state_file"])
    for t in cfg["targets"]:
        name = t["name"]
        iid = t["image_id"]
        url = (f"{LANHU_BASE}/api/project/image?dds_status=1&image_id={iid}"
               f"&team_id={cfg['project']['tid']}&project_id={cfg['project']['pid']}")
        try:
            data = http_get_json(url, cookie)
            ver = data["result"]["versions"][0]["id"]
            state[name] = {"latest_version": ver,
                           "synced_at": datetime.now().isoformat(timespec="seconds")}
        except Exception as e:
            print(f"WARN: 更新 state 失败 {name}: {e}")
    save_state(cfg["state_file"], state)
    print(f"sync 完成：已追加到 {md_path}")
    return 0


# ==================== all ====================

def cmd_all(cfg: dict, cookie: str) -> int:
    cmd_detect(cfg, cookie)
    cmd_extract(cfg, cookie)
    cmd_diff(cfg, cookie)
    return cmd_sync(cfg, cookie)


# ==================== dump（URL → 全部页面 md） ====================

def parse_lanhu_url(url: str) -> dict:
    """从蓝湖 URL 提取 tid/pid/image_id/versionId。

    URL 格式：
    https://lanhuapp.com/web/#/item/project/<stage|product>?tid=xxx&pid=xxx
        &docId=xxx&versionId=xxx&pageId=xxx
    """
    from urllib.parse import urlparse, unquote
    if url.startswith("http"):
        parsed = urlparse(url)
        fragment = parsed.fragment
        if not fragment:
            raise ValueError("Invalid URL: missing fragment")
        query = fragment.split("?", 1)[1] if "?" in fragment else ""
    elif "?" in url:
        query = url.split("?", 1)[1]
    else:
        query = url
    if query.startswith("?"):
        query = query[1:]

    params = {}
    for part in query.split("&"):
        if "=" in part:
            k, v = part.split("=", 1)
            params[k.strip()] = unquote(v.strip())
    result = {
        "tid": params.get("tid"),
        "pid": params.get("pid"),
        "image_id": params.get("docId") or params.get("image_id"),
        "version_id": params.get("versionId"),
        "page_id": params.get("pageId"),
    }
    if not result["pid"] or not result["tid"] or not result["image_id"]:
        raise ValueError(f"URL 缺少必要参数: {result}")
    return result


def cmd_dump(args, cookie: str) -> int:
    """根据蓝湖 URL 拉取对应原型的全部页面文字，生成 md 文档。

    不依赖配置文件；输入 URL → 输出 md。
    """
    url = args.url
    output = args.output
    download_res = args.download_resources

    parsed = parse_lanhu_url(url)
    tid = parsed["tid"]
    pid = parsed["pid"]
    image_id = parsed["image_id"]
    want_version = parsed["version_id"]

    # 1. 拉 image 元信息
    image_url = (f"{LANHU_BASE}/api/project/image?dds_status=1&image_id={image_id}"
                 f"&team_id={tid}&project_id={pid}")
    image_data = http_get_json(image_url, cookie)
    versions = image_data["result"].get("versions", [])
    if not versions:
        print("ERROR: 无版本信息", file=sys.stderr)
        return 1
    if want_version:
        picked = next((v for v in versions if v["id"] == want_version), versions[0])
    else:
        picked = versions[0]
    version_id = picked["id"]
    version_time = picked.get("create_time", "")
    json_url = picked["json_url"]

    # 2. 准备输出路径
    out_md = Path(output)
    if out_md.suffix != ".md":
        out_md = out_md.with_suffix(".md")
    out_dir = out_md.parent / out_md.stem
    out_dir.mkdir(parents=True, exist_ok=True)

    # 3. 下载 index.json
    index_path = out_dir / "index.json"
    download_to(json_url, index_path)
    idx = json.loads(index_path.read_text(encoding="utf-8"))
    pages = idx.get("pages", {})
    print(f"原型共 {len(pages)} 张页面，版本 {version_id} ({version_time})")

    # 4. 下载每页 HTML/JS/mapping
    n_html = 0
    for page_name, meta in pages.items():
        safe = page_name.replace(".html", "").replace("/", "_")
        html_md5 = meta["html"]["sign_md5"]
        js_md5 = meta["dataJs"]["sign_md5"]
        mapping_md5 = meta["mapping_md5"]
        if download_to(f"{OSS_BASE}/{html_md5}", out_dir / f"{safe}.html"):
            n_html += 1
        download_to(f"{OSS_BASE}/{js_md5}", out_dir / f"{safe}.js")
        download_to(f"{OSS_BASE}/{mapping_md5}", out_dir / f"{safe}.mapping.json")
    print(f"已下载 {n_html} 张 HTML（其余从缓存复用）")

    # 5. 可选：下载 resources
    if download_res:
        n_res = 0
        for page_name in pages:
            safe = page_name.replace(".html", "").replace("/", "_")
            mp = out_dir / f"{safe}.mapping.json"
            if not mp.exists():
                continue
            m = json.loads(mp.read_text(encoding="utf-8"))
            for cat in ("styles", "scripts", "images"):
                for rel, info in m.get(cat, {}).items():
                    md5 = info["sign_md5"]
                    u = md5 if md5.startswith("http") else f"{OSS_BASE}/{md5}"
                    if download_to(u, out_dir / rel):
                        n_res += 1
        print(f"已下载 {n_res} 个 resources")

    # 6. 提取所有页面文字
    extracted = {}
    for page_name in pages:
        safe = page_name.replace(".html", "").replace("/", "_")
        html_path = out_dir / f"{safe}.html"
        if html_path.exists():
            extracted[page_name] = extract_texts_from_html(
                html_path.read_text(encoding="utf-8"))

    # 7. 生成 md
    lines = [
        "# 蓝湖原型完整文档\n",
        f"> **来源 URL**：`{url}`",
        f"> **image_id**：`{image_id}`",
        f"> **项目**：`tid={tid} / pid={pid}`",
        f"> **版本**：`{version_id}`（{version_time}）",
        f"> **提取时间**：`{datetime.now().isoformat(timespec='seconds')}`",
        f"> **页面总数**：`{len(pages)}`\n",
    ]

    # 7.1 元数据：Master 导航结构
    doc_js = out_dir / "data" / "document.js"
    if doc_js.exists():
        try:
            nav = extract_nav_from_document(doc_js.read_text(encoding="utf-8"))
            if nav:
                lines.append("## Master 导航结构\n")
                lines.extend(nav)
                lines.append("")
        except Exception:
            pass

    # 7.2 目录
    lines.append("## 目录\n")
    for page_name in sorted(extracted.keys()):
        anchor = page_name.replace(".html", "").replace("/", "_").replace(" ", "-")
        title = page_name.replace(".html", "")
        lines.append(f"- [{title}](#{anchor})")
    lines.append("")

    # 7.3 每页一节
    lines.append("---\n")
    for page_name in sorted(extracted.keys()):
        title = page_name.replace(".html", "")
        anchor = page_name.replace(".html", "").replace("/", "_").replace(" ", "-")
        texts = extracted[page_name]
        lines.append(f"## {title}\n")
        lines.append(f"<a id=\"{anchor}\"></a>\n")
        if not texts:
            lines.append("（无文字内容）\n")
            continue
        for t in texts:
            lines.append(f"- {t}")
        lines.append("")

    out_md.write_text("\n".join(lines), encoding="utf-8")
    print(f"md 文档已生成: {out_md}（{sum(len(v) for v in extracted.values())} 条文字）")
    return 0


def extract_nav_from_document(doc_js_text: str) -> list:
    """从 document.js 中提取一级/二级导航结构。"""
    nav = []
    # document.js 用变量名压缩，这里用正则简单匹配 pageName/url
    pattern = (r'id="([^"]+)".*?pageName="([^"]+)".*?url="([^"]+)"')
    matches = re.findall(pattern, doc_js_text)
    if not matches:
        return []
    nav.append("| ID | 名称 | 页面 |")
    nav.append("|---|---|---|")
    for _id, name, url in matches:
        nav.append(f"| {_id} | {name} | {url} |")
    return nav


# ==================== 入口 ====================

def main():
    parser = argparse.ArgumentParser(description="蓝湖原型监控与差异比对")
    parser.add_argument("--config", "-c", default=DEFAULT_CONFIG_NAME,
                        help="配置文件路径")
    sub = parser.add_subparsers(dest="cmd", required=True)

    for name in ("detect", "extract", "diff", "sync", "all"):
        p = sub.add_parser(name)
        p.add_argument("--config", "-c", default=DEFAULT_CONFIG_NAME)

    # dump 子命令（独立参数）
    p_dump = sub.add_parser("dump",
        help="根据蓝湖 URL 拉取全部页面生成 md 文档（无需配置文件）")
    p_dump.add_argument("--url", required=True, help="蓝湖 URL（含 tid/pid/docId）")
    p_dump.add_argument("--output", "-o", required=True,
        help="输出 md 路径（同名 .md）")
    p_dump.add_argument("--download-resources", action="store_true",
        help="额外下载 CSS/JS/图片资源")

    args = parser.parse_args()

    cookie = load_env()
    if not cookie:
        print("ERROR: LANHU_COOKIE 未设置", file=sys.stderr)
        return 1

    if args.cmd == "dump":
        return cmd_dump(args, cookie)

    # 其他子命令需要配置文件
    cfg_path = Path(args.config)
    if not cfg_path.exists():
        print(f"ERROR: 配置文件不存在 {cfg_path}", file=sys.stderr)
        return 1
    cfg = load_config(cfg_path)

    fn = {"detect": cmd_detect, "extract": cmd_extract, "diff": cmd_diff,
          "sync": cmd_sync, "all": cmd_all}[args.cmd]
    return fn(cfg, cookie)


if __name__ == "__main__":
    sys.exit(main())