# -*- coding: utf-8 -*-
# 剔除线索详情补全：命中 15 词又被规则判 CULL 的记录，逐条打开公告详情页，
# 从正文提取 采购人/代理机构/预算金额/报名截止/投标截止，填回记录供写表；
# 并做两类改判终判（引擎备注里写明可用正文改判的两条）：
#   R2 单一来源：正文注明「面向外部供应商」→ 改判准入（记录移回 pass 数组）
#   R3 资质硬门槛：正文含「或具备增值电信业务经营许可证」类或字 → 改判准入
#   R1 结果公示类跳过（项目已定标/终止/流标，详情无增量价值，省时省配额）
# 白名单站点才抓详情（详情可达性经实测）；白名单外原样透传：
#   联通（瑞数防护，每多一页多一次白屏风险，云上刚跑顺不冒险）
#   移动/电信（列表页拿不到详情直链，无 URL 可开）
#   守正（列表层已带公告编号/采购类型/截止，无增量需求，避免 EdgeOne 挑战）
# 单条详情失败降级跳过（字段留空，写表自然落「未公布」），不让班次崩溃；字段禁编造。
#
# 用法：
#   python3 enrich_cull_details.py --screened screened.json --output screened_enriched.json \
#       --site-name <站点名> --text-dir <正文留痕目录> [--max-details 10]
# 输出与 screen_rule_engine.py 同构：{"pass": [...], "cull": [...], "summary": {...}}
import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)

from screen_rule_engine import LICENSE_SOFT_ALT  # noqa: E402  R3 或字选项复用同一正则

# 站点白名单 → 详情抓取通道（键与各适配器 SITE_NAME 一致）
#   cdp_real  真实 Chrome + CDP 挂载（ccgp 的 PS-XNN 只放这条通道，与 fetch 同款档案）
#   headless  公用无头浏览器（browser_env，失败自动回退移屏有头）
DETAIL_SITES = {
    "中国政府采购网": "cdp_real",
    "全国公共资源交易平台": "headless",
    "深圳阳光采购平台": "headless",
    "中国通用招标网": "headless",
    "中烟电子采购平台": "headless",
    "中国邮政集团官网": "headless",
    "中国人寿集中采购平台": "headless",
    "诚E招": "headless",
    "浙江政府采购网": "headless",
    "中国农业银行·农银e采平台": "headless",
    "金采网": "headless",
    "贵州省招标投标公共服务平台": "headless",   # 详情有公开 JSON 接口，无反爬，无头可达（12-17 实测）
}

INTERVAL = 3          # 同站两条详情间隔下限（通用站）
CCGP_INTERVAL = 8     # ccgp PS-XNN 频控下限（与 fetch 同口径）
CCGP_COOLDOWN = 90    # ccgp 被拦冷却秒数

# ── 正文正则（在去空白后的整页文本上跑，取到的即正文原词，禁编造）──
# 名称字符类排除 & 等粘尾符号（金采网正文「招标人：宁波银行股份有限公司&」实测）
_NAME_CH = r"[^\s，。；、|（）()&＆]{4,45}"
RE_BUYER = re.compile(r"(?:采购人|采购单位|招标人|采购单位名称)\s*[：:]\s*(" + _NAME_CH + r")")
RE_AGENT = re.compile(r"代理机构\s*[：:]\s*(" + _NAME_CH + r")")
RE_BUDGET_WAN = re.compile(r"(?:预算金额|最高限价|采购预算|控制价|预算)[^0-9]{0,15}([\d,]+(?:\.\d+)?)\s*万元")
RE_BUDGET_YUAN = re.compile(r"(?:预算金额|最高限价|采购预算|控制价|预算)[^0-9]{0,15}([\d,]+(?:\.\d+)?)\s*元")
_DATE = r"(\d{4}[年\-/]\d{1,2}[月\-/]\d{1,2}日?\s*(?:\d{1,2}[:：时]\d{2}分?)?)"
# 获取/报名文件时间常写成「X 至 Y」区间，截止意义在末端；先抓整段再取「至/到/~」后的日期
_GET_HEAD = (r"(?:报名截止时间|获取(?:采购|招标|磋商)文件(?:时间|截止时间)|网上获取截止时间)"
             r"[^0-9]{0,8}")
RE_GET_DEADLINE = re.compile(_GET_HEAD + r"(" + _DATE + r".{0,4}(?:至|到|~|—)" + _DATE + r"|" + _DATE + r")")
RE_BID_DEADLINE = re.compile(
    r"(?:投标文件递交截止时间|投标(?:文件)?截止时间|递交(?:投标)?文件截止时间|响应文件递交截止时间)"
    r"[^0-9]{0,8}" + _DATE)
RE_OPEN_TIME = re.compile(r"开标时间[^0-9]{0,8}" + _DATE)


def norm_dt(raw):
    """「2026年12月20日 09:30」→「2026-12-20 09:30」；取不到时刻只留日期。"""
    s = re.sub(r"[ \t\u3000]", "", raw or "")
    m = re.search(r"(\d{4})[年\-/](\d{1,2})[月\-/](\d{1,2})日?\s*(?:(\d{1,2})[:：时](\d{2})?)?分?", s)
    if not m:
        return ""
    base = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    if m.group(4):
        return f"{base} {int(m.group(4)):02d}:{m.group(5) or '00'}"
    return base


def extract_fields(text):
    """从正文文本提取可得字段，返回 dict（取不到的键不出现在结果里）。"""
    flat = re.sub(r"[ \t\r\u3000]+", "", text)
    out = {}
    m = RE_BUYER.search(flat)
    if m:
        out["buyer"] = m.group(1)
    m = RE_AGENT.search(flat)
    if m:
        out["agent"] = m.group(1)
    m = RE_BUDGET_WAN.search(flat) or RE_BUDGET_YUAN.search(flat)
    if m:
        num = float(m.group(1).replace(",", ""))
        if "万元" not in m.group(0):
            num = num / 10000.0
        # 整数万元不带小数点（45 而非 45.0），与公告原文口径一致
        num = round(num, 2)
        out["budget_price"] = f"{int(num) if num == int(num) else num}万元"
    dl = RE_BID_DEADLINE.search(flat) or RE_OPEN_TIME.search(flat)
    if dl:
        out["deadline"] = norm_dt(dl.group(1))
    gl = RE_GET_DEADLINE.search(flat)
    if gl:
        # 区间写法取「至」末端日期 group(3)，单值写法取 group(4)；两者必有其一
        raw = gl.group(3) or gl.group(4)
        out["get_deadline"] = norm_dt(raw)
    return out


def wait_body_text(page, min_len=300, max_wait=15):
    """轮询等正文渲染（SPA 站 8-15 秒出文），返回最长一次的 body 文本。"""
    deadline = time.time() + max_wait
    best = ""
    while time.time() < deadline:
        try:
            txt = page.inner_text("body") or ""
        except Exception:
            txt = ""
        if len(txt) > len(best):
            best = txt
        if len(best) >= min_len:
            break
        time.sleep(1)
    return best


def fetch_texts_headless(url_list, detail_timeout):
    """通用通道：browser_env 无头优先（失败回退移屏有头），同一页面顺序访问。"""
    from playwright.sync_api import sync_playwright
    from browser_env import open_with_fallback
    results = {}
    with sync_playwright() as p:
        ctx = page = mode = None
        try:
            ctx, page, mode = open_with_fallback(p, "cull_detail")
            print(f"  详情通道 headless 模式={mode}", flush=True)
            for u in url_list:
                try:
                    page.goto(u, wait_until="domcontentloaded", timeout=detail_timeout * 1000)
                    results[u] = wait_body_text(page)
                except Exception as e:
                    print(f"  详情失败降级：{u[:60]}…（{str(e)[:80]}）", flush=True)
                    results[u] = ""
                time.sleep(INTERVAL)
        except Exception as e:
            print(f"  浏览器启动失败，全部详情降级：{str(e)[:120]}", flush=True)
            results = {u: "" for u in url_list}
        finally:
            if ctx:
                try:
                    ctx.close()
                except Exception:
                    pass
    return results


# ── ccgp 专用：真实 Chrome + CDP（与 fetch 同款档案/端口/防拦逻辑，内嵌零依赖）──
CCGP_PROFILE = os.path.join(os.environ.get("TMPDIR", "/tmp"), "ccgp_chrome_profile")
CCGP_PORTS = [9265, 9295, 9325]


def _ccgp_find_chrome():
    for c in (shutil.which("google-chrome"), shutil.which("google-chrome-stable"),
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
        if c and os.path.exists(c):
            return c
    raise RuntimeError("找不到 Chrome 可执行文件")


def _ccgp_cdp_alive(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
            return bool(json.loads(r.read().decode("utf-8")).get("Browser"))
    except Exception:
        return False


def _ccgp_port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if hasattr(s, "set_proxy"):
            s.set_proxy(None)
        s.settimeout(2)
        return s.connect_ex(("127.0.0.1", port)) != 0


def _ccgp_is_blocked(page):
    try:
        title = page.title()
        if "403" in title or "频繁" in title:
            return True
        html = page.content()
        return ("频繁访问" in html[:4000]) or ("403 Forbidden" in html[:4000])
    except Exception:
        return True


def fetch_texts_cdp_real(url_list, detail_timeout):
    """ccgp 通道：普通方式拉起真实 Chrome（复用 fetch 种过 Cookie 的档案）挂 CDP。
    被拦一次冷却重试，二次被拦则剩余全部降级（不硬磕，详情是增强非主链路）。"""
    from playwright.sync_api import sync_playwright
    results = {}
    chrome = _ccgp_find_chrome()
    proc = cdp = None
    for port in CCGP_PORTS:
        if not _ccgp_port_free(port):
            continue
        args = [chrome, f"--remote-debugging-port={port}",
                f"--user-data-dir={CCGP_PROFILE}",
                "--no-first-run", "--no-default-browser-check", "--window-size=1440,900"]
        if sys.platform in ("darwin", "linux"):
            args += ["--no-sandbox", "--disable-gpu", "--window-position=-32000,-32000"]
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 30
        while time.time() < deadline:
            if _ccgp_cdp_alive(port):
                cdp = f"http://127.0.0.1:{port}"
                break
            if proc.poll() is not None:
                break
            time.sleep(0.5)
        if cdp:
            break
        if proc.poll() is None:
            proc.terminate()
    if not cdp:
        print("  ccgp 详情通道：Chrome 拉起失败，全部降级", flush=True)
        return {u: "" for u in url_list}
    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(cdp)
            ctx = browser.contexts[0]
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            for i, u in enumerate(url_list):
                if i:
                    time.sleep(CCGP_INTERVAL)
                try:
                    page.goto(u, wait_until="domcontentloaded", timeout=detail_timeout * 1000)
                    time.sleep(7)
                    if _ccgp_is_blocked(page):
                        print(f"  ccgp 详情被拦，冷却 {CCGP_COOLDOWN}s 后重试", flush=True)
                        time.sleep(CCGP_COOLDOWN)
                        page.goto(u, wait_until="domcontentloaded", timeout=detail_timeout * 1000)
                        time.sleep(7)
                        if _ccgp_is_blocked(page):
                            print("  ccgp 详情二次被拦，剩余全部降级", flush=True)
                            break
                    results[u] = wait_body_text(page, min_len=200, max_wait=6)
                except Exception as e:
                    print(f"  ccgp 详情失败降级：{u[:60]}…（{str(e)[:80]}）", flush=True)
                    results[u] = ""
            browser.close()
    finally:
        time.sleep(1)
        if proc and proc.poll() is None:
            proc.terminate()
    results.update({u: "" for u in url_list if u not in results})
    return results


def enrich(screened, site_name, text_dir, max_details, detail_timeout):
    """主流程：过滤 → 逐条抓正文 → 提取字段填回 → R2/R3 改判 → 重排 pass/cull。
    返回 (enriched dict, 统计 dict)。"""
    cull = screened.get("cull", [])
    passed = list(screened.get("pass", []))
    channel = DETAIL_SITES.get(site_name)
    stats = {"site": site_name, "channel": channel, "cull_total": len(cull),
             "skipped_r1": 0, "no_url": 0, "fetched": 0, "failed": 0,
             "promoted_r2": 0, "promoted_r3": 0, "enriched_fields": 0}

    if not channel:
        print(f"{site_name}：不在详情补全白名单（联通瑞数/移动电信无详情直链/守正列表已带），"
              f"{len(cull)} 条按列表层口径原样写表")
        return screened, stats

    todo = []
    kept = []
    for rec in cull:
        tag = str(rec.get("rule_tag") or "")
        url = str(rec.get("detail_url") or "")
        if tag == "R1":
            # R1 跳过的是抓详情这一步，记录本身仍是剔除结论，必须保留写表
            stats["skipped_r1"] += 1
            kept.append(rec)
            continue
        if not (url.startswith("http") or url.startswith("file://")):
            stats["no_url"] += 1
            kept.append(rec)
            continue
        todo.append(rec)
    if not todo:
        print(f"剔除 {len(cull)} 条：R1 跳过 {stats['skipped_r1']} 条，"
              f"无详情链接 {stats['no_url']} 条，无可补详情记录")
        return screened, stats
    todo = todo[:max_details]
    print(f"待补详情 {len(todo)} 条（R1 跳过 {stats['skipped_r1']}，"
          f"无链接 {stats['no_url']}，超出上限截断 {len(cull) - stats['skipped_r1'] - stats['no_url'] - len(todo)}）")

    url_list = [r["detail_url"] for r in todo]
    texts = (fetch_texts_cdp_real(url_list, detail_timeout) if channel == "cdp_real"
             else fetch_texts_headless(url_list, detail_timeout))

    os.makedirs(text_dir, exist_ok=True)
    for rec in todo:
        url = rec["detail_url"]
        text = texts.get(url, "")
        if text:
            stats["fetched"] += 1
            safe = re.sub(r"[^0-9A-Za-z\u4e00-\u9fa5]", "_",
                          str(rec.get("record_key") or url))[:60]
            with open(os.path.join(text_dir, f"{safe}.txt"), "w", encoding="utf-8") as f:
                f.write(text)
        else:
            stats["failed"] += 1
            kept.append(rec)
            continue
        fields = extract_fields(text)
        for k, v in fields.items():
            # 列表层已有真实值的字段不被正文覆盖，只补缺
            if not str(rec.get(k) or "").strip():
                rec[k] = v
                stats["enriched_fields"] += 1
        rec["detail_enriched"] = True

        # 改判终判（引擎备注允许的两类；R4 正文改不了主营判定）
        tag = str(rec.get("rule_tag") or "")
        if tag == "R2" and "面向外部供应商" in text:
            rec.pop("cull_reason", None)
            rec["enrich_verdict"] = "PASS"
            rec["enrich_note"] = "详情正文注明面向外部供应商，按引擎 R2 备注改判准入"
            passed.append(rec)
            stats["promoted_r2"] += 1
            continue
        if tag == "R3" and LICENSE_SOFT_ALT.search(text):
            rec.pop("cull_reason", None)
            rec["enrich_verdict"] = "PASS"
            rec["enrich_note"] = "详情正文含「或具备增值电信业务经营许可证」类或字选项，按引擎 R3 口径改判准入"
            passed.append(rec)
            stats["promoted_r3"] += 1
            continue
        kept.append(rec)

    print(f"详情补全完成：抓到正文 {stats['fetched']} 条（失败降级 {stats['failed']}），"
          f"补字段 {stats['enriched_fields']} 个，"
          f"改判准入 R2 {stats['promoted_r2']} 条 / R3 {stats['promoted_r3']} 条")

    return {"pass": passed, "cull": kept,
            "summary": {"total": len(passed) + len(kept),
                        "pass": len(passed), "cull": len(kept)}}, stats


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--screened", required=True, help="screen_rule_engine.py 输出 JSON")
    parser.add_argument("--output", required=True, help="补全后 JSON 输出路径")
    parser.add_argument("--site-name", required=True)
    parser.add_argument("--text-dir", default="detail_text", help="正文留痕目录")
    parser.add_argument("--max-details", type=int, default=10, help="单班次详情抓取条数上限")
    parser.add_argument("--detail-timeout", type=int, default=30, help="单条详情页加载超时秒数")
    args = parser.parse_args()

    with open(args.screened, encoding="utf-8") as f:
        screened = json.load(f)
    if not screened.get("cull"):
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(screened, f, ensure_ascii=False, indent=1)
        print("剔除 0 条，详情补全跳过")
        return

    enriched, stats = enrich(screened, args.site_name, args.text_dir,
                             args.max_details, args.detail_timeout)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(enriched, f, ensure_ascii=False, indent=1)
    print(f"输出 {args.output}：准入 {enriched['summary']['pass']} 条，"
          f"剔除 {enriched['summary']['cull']} 条")


if __name__ == "__main__":
    main()
