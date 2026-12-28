# -*- coding: utf-8 -*-
# 剔除+准入线索详情补全：命中 15 词的记录（剔除与准入两类）逐条取公告正文，
# 从正文提取 采购人/代理机构/预算金额/报名截止/投标截止，填回记录供写表；
# 提取不到照旧写「未公布」禁编造（12-21 用户拍板：准入记录补全后主表截止时间
# 不再整列「未公布」，评分 B2 项随填回的截止时间自动按剩余天数重算）。
# 剔除记录另做两类改判终判（引擎备注里写明可用正文改判的两条）：
#   R2 单一来源：正文注明「面向外部供应商」→ 改判准入（记录移回 pass 数组）
#   R3 资质硬门槛：正文含「或具备增值电信业务经营许可证」类或字 → 改判准入
#   R1 结果公示类跳过（项目已定标/终止/流标，详情无增量价值，省时省配额）
# 白名单站点才抓详情（详情可达性经实测）；白名单外原样透传：
#   联通（瑞数防护，每多一页多一次白屏风险，云上刚跑顺不冒险）
#   移动/电信（列表页拿不到详情直链，无 URL 可开）
#   守正（列表层已带公告编号/采购类型/截止，无增量需求，避免 EdgeOne 挑战）
# 通道四类：
#   headless    公用无头浏览器（browser_env，失败自动回退移屏有头）
#   cdp_real    真实 Chrome + CDP（ccgp 的 PS-XNN 只放这条通道，与 fetch 同款档案）
#   record_text 列表行内嵌正文全文（人保/中信金采 list_excerpt），本地提取零浏览器
#   oss_doc     详情 URL 即附件直链（中银三星人寿 OSS docx/pdf 匿名下载本地解析），零浏览器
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
#   cdp_real    真实 Chrome + CDP 挂载（ccgp 的 PS-XNN 只放这条通道，与 fetch 同款档案）
#   headless    公用无头浏览器（browser_env，失败自动回退移屏有头）
#   record_text 列表行内嵌正文全文（list_excerpt），本地提取零浏览器零成本
#   oss_doc     详情 URL 即附件直链（docx/pdf 匿名下载本地解析），零浏览器零成本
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
    "南方电网供应链统一服务平台": "headless",     # 大汉 CMS 静态站详情直出，无反爬（12-21 实测）
    "中国华能电子商务平台": "cdp_real",           # 瑞数防护：无头空文，真 Chrome CDP 正文 1834 字（12-21 实测）
    "国家管网集团数字供应链平台": "headless",     # SPA 详情无头可渲染，正文 2898 字含截止时间（12-21 实测）
    "天津阳光采购服务平台": "headless",           # SPA 详情无头可渲染，正文 873 字含招标人/采购人/代理机构/成交价（12-28 实测）
    "人保e采": "record_text",                    # 列表接口 text 字段内嵌正文全文，与详情页同源
    "中信金控采购共享平台": "record_text",        # 同人保，text-part-text 容器同源
    "中银三星人寿官网": "oss_doc",               # detail_url 即 OSS 附件直链（docx/pdf），匿名可下（12-24 实测）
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
_DATE = r"(\d{4}[年\-/]\d{1,2}[月\-/]\d{1,2}日?\s*(?:\d{1,2}[:：时]\d{2}分?(?:\d{1,2}秒?)?)?)"
# 获取/报名文件时间常写成「X 至 Y」区间，截止意义在末端；先抓整段再取「至/到/~」后的日期
_GET_HEAD = (r"(?:报名截止时间|获取(?:采购|招标|磋商)文件(?:时间|截止时间)|网上获取截止时间)"
             r"[^0-9]{0,8}")
RE_GET_DEADLINE = re.compile(_GET_HEAD + r"(" + _DATE + r".{0,4}(?:至|到|~|—)" + _DATE + r"|" + _DATE + r")")
RE_BID_DEADLINE = re.compile(
    r"(?:投标文件递交截止时间|投标(?:文件)?截止时间|递交(?:投标)?文件截止时间|响应文件递交截止时间"
    r"|报价截止时间|响应报价截止时间)"
    r"[^0-9]{0,8}" + _DATE)
RE_OPEN_TIME = re.compile(r"开标时间[^0-9]{0,8}" + _DATE)

# 国家管网询比类公告散文式写法（12-21 实测）：「请于X前递交项目响应文件」
# 「于X前，登录…报名」「下载询比文件」——关键词在句中、日期后有「前」字收尾
RE_SUBMIT_BEFORE = re.compile(
    r"于" + _DATE + r"前[^。]{0,40}?(?:报名|递交|下载询比文件)")
RE_OPEN_BEFORE = re.compile(r"响应文件的开启时间" + _DATE)
# 国铁写法（12-21 实测）：「请于X至Y（北京时间）登录…下载电子招标文件」——区间末端为获取截止
# _DATE 自带一个捕获组，此处区间共 2 组：group(1)=起 group(2)=止
RE_GET_RANGE_DL = re.compile(
    r"请于" + _DATE + r".{0,4}至" + _DATE + r"[^。]{0,30}?(?:下载|获取)(?:电子)?(?:招标|采购|磋商|询比)文件")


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
    dl = RE_BID_DEADLINE.search(flat) or RE_OPEN_TIME.search(flat) or RE_OPEN_BEFORE.search(flat)
    if dl:
        out["deadline"] = norm_dt(dl.group(1))
    gl = RE_GET_DEADLINE.search(flat)
    if gl:
        # 区间写法取「至」末端日期 group(3)，单值写法取 group(4)；两者必有其一
        raw = gl.group(3) or gl.group(4)
        out["get_deadline"] = norm_dt(raw)
    else:
        # 国家管网式报名/下载截止：「于X前…报名/下载」
        sb = RE_SUBMIT_BEFORE.search(flat)
        if sb:
            out["get_deadline"] = norm_dt(sb.group(1))
        else:
            # 国铁式区间下载：「请于X至Y…下载招标文件」，取止端 group(2)
            gr = RE_GET_RANGE_DL.search(flat)
            if gr:
                out["get_deadline"] = norm_dt(gr.group(2))
    return out


def strip_tags(html):
    """HTML 正文剥标签压空白为明文（record_text 通道备用，list_excerpt 已剥过）。"""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&")
                .replace("&lt;", "<").replace("&gt;", ">")
                .replace("&quot;", "\"").replace("&#39;", "'"))
    return re.sub(r"\s+", " ", text).strip()


def fields_from_record_text(rec):
    """record_text 通道：从列表行内嵌正文本地提取字段，零浏览器零成本。
    返回 (fields dict, full_text)；list_excerpt 是 fetch 层剥标签后的明文，直接喂正则。"""
    text = str(rec.get("list_excerpt") or "")
    if not text.strip():
        return {}, ""
    return extract_fields(text), text


def _doc_text_from_bytes(raw: bytes, url: str) -> str:
    """按内容指纹分流解析 docx / pdf，返回纯文本。PDF 有文字层才收，
    扫描图片型返回空串（走降级「未公布」，不硬磕读图）。"""
    if raw[:4] == b"PK\x03\x04":
        from docx import Document
        from io import BytesIO
        doc = Document(BytesIO(raw))
        parts = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for t in doc.tables:
            for row in t.rows:
                cells = [c.text.strip() for c in row.cells]
                if any(cells):
                    parts.append(" | ".join(cells))
        return "\n".join(parts)
    if raw[:5] == b"%PDF-":
        import fitz
        pdf = fitz.open(stream=raw, filetype="pdf")
        pages = [pg.get_text().strip() for pg in pdf]
        joined = "\n".join(x for x in pages if x)
        if not joined:
            # 逐页全空 = 扫描图片型无文字层（短公告单页几十字也算有文字层，不误杀）
            return ""
        return joined
    raise RuntimeError(f"未知附件格式（头部 {raw[:8]!r}）：{url[:80]}")


def fetch_texts_oss_doc(url_list, detail_timeout):
    """oss_doc 通道：detail_url 即附件直链，匿名下载后本地解析，零浏览器。
    单条失败降级空串（写表落「未公布」），不让班次崩溃。"""
    results = {}
    for u in url_list:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
            raw = urllib.request.urlopen(req, timeout=detail_timeout).read()
            results[u] = _doc_text_from_bytes(raw, u)
        except Exception as e:
            print(f"  附件解析失败降级：{u[:60]}…（{str(e)[:80]}）", flush=True)
            results[u] = ""
        time.sleep(INTERVAL)
    return results


def _dump_text(text_dir, rec, text, suffix=""):
    """正文留痕：文件名取记录键（或详情链接）清洗后的安全串。"""
    safe = re.sub(r"[^0-9A-Za-z\u4e00-\u9fa5]", "_",
                  str(rec.get("record_key") or rec.get("detail_url") or "record"))[:60]
    if suffix:
        safe += f"_{suffix}"
    with open(os.path.join(text_dir, f"{safe}.txt"), "w", encoding="utf-8") as f:
        f.write(text)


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


def _goto_fresh(page, url, timeout_ms):
    """SPA 站详情是同一路由仅 hash 变化（如 #/detail?id=x），连续 goto 会被当成
    同文档导航不触发重渲染，页面停留在上一条内容上（12-21 华能实测留痕两文件同文）。
    统一先去 about:blank 再进目标页，强制整页重载。"""
    try:
        cur = page.url or ""
    except Exception:
        cur = ""
    if cur.startswith("http") and cur.split("#")[0] == url.split("#")[0]:
        page.goto("about:blank", wait_until="domcontentloaded", timeout=timeout_ms)
        time.sleep(0.5)
    page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)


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
                    _goto_fresh(page, u, detail_timeout * 1000)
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
                    _goto_fresh(page, u, detail_timeout * 1000)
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
    准入记录同样补全（12-21 用户拍板）：从正文提取 采购人/代理机构/预算/两个截止时间
    填回原记录，准入结论不变；提取不到照旧写「未公布」禁编造。
    返回 (enriched dict, 统计 dict)。"""
    cull = screened.get("cull", [])
    passed = list(screened.get("pass", []))
    channel = DETAIL_SITES.get(site_name)
    stats = {"site": site_name, "channel": channel, "cull_total": len(cull),
             "pass_total": len(passed),
             "skipped_r1": 0, "no_url": 0, "fetched": 0, "failed": 0,
             "promoted_r2": 0, "promoted_r3": 0, "enriched_fields": 0,
             "pass_enriched": 0, "pass_truncated": 0, "cull_truncated": 0}

    if not channel:
        print(f"{site_name}：不在详情补全白名单（联通瑞数/移动电信无详情直链/守正列表已带），"
              f"准入 {len(passed)} 条 + 剔除 {len(cull)} 条按列表层口径原样写表")
        return screened, stats

    # record_text 通道：列表行内嵌全文，准入+剔除一起本地提取，零浏览器不受上限约束
    if channel == "record_text":
        os.makedirs(text_dir, exist_ok=True)
        for rec in passed + cull:
            fields, text = fields_from_record_text(rec)
            if not text:
                continue
            _dump_text(text_dir, rec, text, suffix="list")
            for k, v in fields.items():
                if not str(rec.get(k) or "").strip():
                    rec[k] = v
                    stats["enriched_fields"] += 1
        stats["pass_enriched"] = len(passed)
        print(f"record_text 通道：列表行内嵌正文提取，补字段 {stats['enriched_fields']} 个"
              f"（准入 {len(passed)} 条 + 剔除 {len(cull)} 条全量处理）")
        return {"pass": passed, "cull": cull,
                "summary": {"total": len(passed) + len(cull),
                            "pass": len(passed), "cull": len(cull)}}, stats

    # headless / cdp_real 通道：剔除记录走 R1 跳过 + R2/R3 改判原流程；
    # 准入记录全部进入详情队列（超上限按窗口序截断，截断计数不丢记录）。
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
    for rec in passed:
        url = str(rec.get("detail_url") or "")
        if not (url.startswith("http") or url.startswith("file://")):
            stats["no_url"] += 1
            continue
        todo.append(rec)
    quota = max_details
    if len(todo) > quota:
        stats["pass_truncated"] = max(0, len(passed) - quota)
        stats["cull_truncated"] = (len(todo) - quota) - stats["pass_truncated"]
        todo = todo[:quota]
    if not todo:
        print(f"剔除 {len(cull)} 条：R1 跳过 {stats['skipped_r1']} 条，"
              f"无详情链接 {stats['no_url']} 条，无可补详情记录")
        return screened, stats
    print(f"待补详情 {len(todo)} 条（其中准入 {len(passed) - stats['pass_truncated']} 条；"
          f"R1 跳过 {stats['skipped_r1']}，无链接 {stats['no_url']}，"
          f"准入截断 {stats['pass_truncated']}，剔除截断 {stats['cull_truncated']}）")

    url_list = [r["detail_url"] for r in todo]
    texts = (fetch_texts_cdp_real(url_list, detail_timeout) if channel == "cdp_real"
             else fetch_texts_oss_doc(url_list, detail_timeout) if channel == "oss_doc"
             else fetch_texts_headless(url_list, detail_timeout))

    os.makedirs(text_dir, exist_ok=True)
    for rec in todo:
        url = rec["detail_url"]
        text = texts.get(url, "")
        is_pass = rec in passed
        if text:
            stats["fetched"] += 1
            _dump_text(text_dir, rec, text)
        else:
            stats["failed"] += 1
            if not is_pass:
                kept.append(rec)
            continue
        fields = extract_fields(text)
        for k, v in fields.items():
            # 列表层已有真实值的字段不被正文覆盖，只补缺
            if not str(rec.get(k) or "").strip():
                rec[k] = v
                stats["enriched_fields"] += 1
        rec["detail_enriched"] = True
        if is_pass:
            # 准入记录只补字段不改结论，改判逻辑仅适用于剔除记录
            stats["pass_enriched"] += 1
            continue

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
          f"准入补全 {stats['pass_enriched']} 条，"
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
    if not screened.get("cull") and not screened.get("pass"):
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(screened, f, ensure_ascii=False, indent=1)
        print("准入 0 条 + 剔除 0 条，详情补全跳过")
        return

    enriched, stats = enrich(screened, args.site_name, args.text_dir,
                             args.max_details, args.detail_timeout)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(enriched, f, ensure_ascii=False, indent=1)
    print(f"输出 {args.output}：准入 {enriched['summary']['pass']} 条，"
          f"剔除 {enriched['summary']['cull']} 条")


if __name__ == "__main__":
    main()
