# -*- coding: utf-8 -*-
# 中国核工业集团电子采购平台（www.cnncecp.com）适配器 —— 列表抓取型（A型，纯 HTTP，零浏览器依赖）
# 站点侦察结论（2026-12-18 探针实测）：
#   1. 【A型实锤】各栏目列表为服务端模板静态翻页：/xzbgg/index.jhtml 起，
#      index_2.jhtml ~ index_2626.jhtml；共 44634 条 / 2626 页 / 每页 20 条。
#      curl 无 Cookie 直连即得完整 HTML（带瑞数标记但列表页放行）。
#   2. 列表条目自带发布日期 <span class="Right Gray">YYYY-MM-DD</span>、
#      文件下载截止 <em class="Red">文件下载截止：…</em>、状态标签
#      （[正在报名] Green / [变更公告] Blue / [报名结束] Red 等）、详情链接 /<栏目>/<id>.jhtml。
#      排序为发布时间严格倒序（首日 2026-12-18 → 尾页 2015-07-14 实测）。
#   3. 抓取范围对齐用户截图筛选条件（列表只框「招标公告」栏目，与移动电信同理抓采购公告本体）：
#      招标公告 xzbgg（用户截图框定栏目）为主；资审/候选人/结果/终止等公示类由
#      「招标信息聚合页」zhzbxx 与「非招标信息聚合页」zhfzbxx 覆盖——两聚合页每页条目
#      自带所属子栏目标注。默认 CHANNELS 取 xzbgg + zhzbxx + zhfzbxx 三路，
#      记录按所属子栏目打 doc_type 标，15 词命中交给链路第二道门，适配器不做词匹配。
#   4. 【详情页反爬】详情 /xzbgg/<id>.jhtml 被瑞数 302 到 /captcha.html?noticeId=<id>
#      （滑块拼图，安吉 plus verify.js）。已复现纯 HTTP 过验流程：
#        a) GET 详情页 → 302 captcha.html（种瑞数 Cookie）
#        b) POST /captcha/get（JSON：captchaType=blockPuzzle, captchaId=<noticeId>,
#           clientUid 随机, ts 毫秒）→ repData 带 originalImageBase64（310x155 背景图）、
#           jigsawImageBase64（滑块小图）、token、secretKey
#        c) SSD+alpha 模板匹配找缺口 x（拼块有效区裁剪后按行段匹配；2026-12-18 实测 x=179 通过）
#        d) AES-ECB-PKCS7（key=secretKey）加密 pointJson 与 "token---pointJson"
#        e) POST /captcha/check（form：pointJson/token/captchaId/clientUid/ts/captchaVerification）
#           → 302 回详情页即通过；服务端沿 302 链种会话 Cookie
#        f) 带 Cookie 重访详情页 → 200 全文（ urllib 自动重定向会丢 302 中间跳的
#           Set-Cookie，必须手动逐跳跟随）
#   5. 【正文形态】详情页正文是 pdfjs viewer iframe 内嵌的扫描图片型 PDF
#      （/jypt/download.svc?id=<hex>&token=<tok>，4 页全图片无文本层，
#      与 ctbpsp 十八里店判例同款）——正文获取走「PDF 下载 + 多模态读图」，
#      enrich 详情补全环节按白名单口径整站跳过（扫描件读图成本高，列表层信息已够初审）。
#   6. 频控：列表页连打未见验证码（curl 连续 5 页正常）；仍保持 1.5 秒页间隔。
#      过验 Cookie 有站级效力（同一会话连续详情页复用），详情逐条走时若再次 302
#      captcha.html 则对该条重走一遍过验流程。
#   7. 站内搜索 search.jspx?q=<词>&rangedatabase=title&fid=489 可用（"短信" 全站 65 条，
#      每页 20 条可翻页），作为 A 型通路的备用入口（本适配器暂不启用，留作日后 B 型改造）。
import argparse
import base64
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import urllib.error
import http.cookiejar
from datetime import date, datetime

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)
from common.date_utils import parse_date  # noqa: E402

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes  # noqa: E402
from cryptography.hazmat.primitives import padding as aes_pad  # noqa: E402

SITE_NAME = "中国核工业集团电子采购平台"
BASE = "https://www.cnncecp.com"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
PAGE_SIZE = 20          # 站方写死每页 20 条
MAX_PAGES = 60          # 单栏目单窗口翻页上限（单日约 10-30 条 = 1-2 页，60 页余量充足）
PAGE_SLEEP = 1.5        # 页间间隔秒
REQ_TIMEOUT = 40        # 单请求超时秒

# 抓取范围（对齐截图 + 聚合页覆盖公示类；键=栏目路径，值=中文名）
CHANNELS = {
    "/xzbgg": "招标公告",
    "/zhzbxx": "招标信息（聚合）",
    "/zhfzbxx": "非招标信息（聚合）",
}

# 列表条目结构（2026-12-18 实测两种形态）：
#   子栏目页: <li><span class="Right Gray">日期</span><span class="Right Right20">
#             <em class="Red">文件下载截止：…</em></span>[换行]<span class="Blue">[变更公告]</span>
#             <a href="/xzbgg/2210416.jhtml">标题</a></li>
#   聚合页:   <li><span class="Green">[<a href="/xxx/index.jhtml">子栏目</a>]</span>
#             <a href="/xxx/<id>.jhtml" class="text">标题</a><span class="time"><em>日期</em></span></li>
LI_RE = re.compile(
    r'<li>((?:(?!</li>).)*?<a href="(/[a-z]+/(\d+)\.jhtml)"[^>]*>([^<]+)</a>(?:(?!</li>).)*)</li>',
    re.S)
DATE_RE = re.compile(r'Right Gray">(\d{4}-\d\d-\d\d)|<em>\s*(\d{4}-\d\d-\d\d)\s*</em>')
DL_DEADLINE_RE = re.compile(r'文件下载截止[：:]\s*([\d\-]+ [\d:]+)')
AGG_CHANNEL_RE = re.compile(r'\[<a href="/[a-z]+/index\.jhtml"[^>]*>([^<]+)</a>\]')


class CnncecpClient:
    """带 Cookie 罐与手动重定向跟随的 HTTP 客户端（瑞数 302 中间跳的 Set-Cookie 必须逐跳收）。"""

    def __init__(self):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPCookieProcessor(self.cj))
        self.opener.addheaders = [("User-Agent", UA)]

    def req(self, url, data=None, headers=None):
        """单跳请求：不自动跟随重定向。返回 (status, headers dict, body bytes)。"""
        h = {"Referer": f"{BASE}/xzbgg/index.jhtml"}
        if headers:
            h.update(headers)
        try:
            resp = self.opener.open(urllib.request.Request(url, data=data, headers=h), timeout=REQ_TIMEOUT)
            return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def follow_all(self, url, data=None, headers=None):
        """手动逐跳跟随 302（每跳 Set-Cookie 自动入罐），返回最终 (status, body)。"""
        for _ in range(6):
            st, hd, body = self.req(url, data=data, headers=headers)
            data = None  # 只有第一跳带 POST 体
            loc = hd.get("Location")
            if st in (301, 302, 303, 307) and loc:
                url = loc if loc.startswith("http") else BASE + loc
                continue
            return st, body
        return st, body


def aes_ecb_encrypt(plaintext: str, key: str) -> str:
    # 与站方 ase.js 等价：CryptoJS.AES ECB + PKCS7，key 为 Utf8 原串
    padder = aes_pad.PKCS7(128).padder()
    padded = padder.update(plaintext.encode("utf-8")) + padder.finalize()
    enc = Cipher(algorithms.AES(key.encode("utf-8")), modes.ECB()).encryptor()
    return base64.b64encode(enc.update(padded) + enc.finalize()).decode()


def find_gap_x(bg_png: bytes, block_png: bytes) -> int:
    """滑块拼图缺口定位：拼块按 alpha 有效区裁剪后，在背景同尺寸行段上做 SSD 模板匹配。
    2026-12-18 实测：x=179 与人工目测一致，check 通过。"""
    bg = np.asarray(Image.open(io.BytesIO(bg_png)).convert("RGB"), dtype=np.float32)
    a = np.asarray(Image.open(io.BytesIO(block_png)).convert("RGBA"))
    alpha = a[:, :, 3] / 255.0
    cols = np.where(alpha.sum(axis=0) > 3)[0]
    rows = np.where(alpha.sum(axis=1) > 3)[0]
    x0, x1 = int(cols.min()), int(cols.max()) + 1
    y0, y1 = int(rows.min()), int(rows.max()) + 1
    blk = a[y0:y1, x0:x1, :3].astype(np.float32)
    mask = alpha[y0:y1, x0:x1]
    sh, sw = blk.shape[:2]
    best_score, best_x = float("inf"), 0
    for x in range(0, bg.shape[1] - sw + 1):
        win = bg[y0:y1, x:x + sw, :]
        score = (((win - blk) ** 2).sum(axis=2) * mask).sum()
        if score < best_score:
            best_score, best_x = score, x
    return best_x


def solve_captcha(client: CnncecpClient, notice_id: str) -> None:
    """纯 HTTP 过瑞数滑块：get 图 → 匹配缺口 → AES 加密 → check。
    check 302 回 captcha.html 即失败（就地崩溃，不静默重试）。"""
    st, _, _ = client.req(f"{BASE}/xzbgg/{notice_id}.jhtml")   # 种瑞数 Cookie
    payload = json.dumps({
        "captchaType": "blockPuzzle",
        "captchaId": notice_id,
        "clientUid": os.urandom(8).hex(),
        "ts": int(time.time() * 1000),
    }).encode("utf-8")
    st, _, body = client.req(
        f"{BASE}/captcha/get", data=payload,
        headers={"Content-Type": "application/json;charset=UTF-8",
                 "X-Requested-With": "XMLHttpRequest",
                 "Referer": f"{BASE}/captcha.html?noticeId={notice_id}",
                 "Origin": BASE})
    res = json.loads(body)
    if res.get("repCode") != "0000":
        raise RuntimeError(f"中核 captcha/get 失败：repCode={res.get('repCode')} {res.get('repMsg')}")
    rd = res["repData"]
    token, key = rd["token"], rd["secretKey"]
    gap_x = find_gap_x(base64.b64decode(rd["originalImageBase64"]),
                       base64.b64decode(rd["jigsawImageBase64"]))
    point_json = json.dumps({"x": float(gap_x), "y": 5.0})
    form = urllib.parse.urlencode({
        "captchaType": "blockPuzzle",
        "pointJson": aes_ecb_encrypt(point_json, key),
        "token": token,
        "captchaId": notice_id,
        "clientUid": os.urandom(8).hex(),
        "ts": str(int(time.time() * 1000)),
        "captchaVerification": aes_ecb_encrypt(f"{token}---{point_json}", key),
    }).encode("utf-8")
    st, hd, _ = client.req(
        f"{BASE}/captcha/check", data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "Referer": f"{BASE}/captcha.html?noticeId={notice_id}",
                 "Origin": BASE})
    loc = hd.get("Location") or ""
    if "captcha.html" in loc:
        raise RuntimeError(f"中核滑块校验失败（noticeId={notice_id}，缺口x={gap_x}），链路中止")
    client.follow_all(loc if loc.startswith("http") else BASE + loc)


def fetch_detail_html(client: CnncecpClient, detail_path: str) -> str:
    """取详情页 HTML；被瑞数 302 验证码时自动过一次滑块再取。
    返回详情页 HTML 原文（含标题/发布时间/PDF iframe 地址）。"""
    st, hd, body = client.req(BASE + detail_path)
    loc = hd.get("Location") or ""
    if "captcha.html" in loc:
        nid_m = re.search(r"noticeId=(\d+)", loc)
        notice_id = nid_m.group(1) if nid_m else re.search(r"/(\d+)\.jhtml", detail_path).group(1)
        solve_captcha(client, notice_id)
        st, body = client.follow_all(BASE + detail_path)
    html = body.decode("utf-8", "ignore")
    if "captcha.html" in client.req(BASE + detail_path)[1].get("Location", ""):
        raise RuntimeError(f"中核详情页过验后仍被拦截：{detail_path}")
    return html


def parse_list_page(html: str, channel_key: str, channel_label: str, is_agg: bool):
    """解析列表页：返回 (records 数组, 本页最早日期 or None)。
    聚合页条目带子栏目标注（[招标公告] 等），写入 doc_type。"""
    records = []
    dates = []
    for m in LI_RE.finditer(html):
        whole, url, nid, title = m.group(1), m.group(2), m.group(3), m.group(4)
        dm = DATE_RE.search(whole)
        if not dm:
            continue
        pub = dm.group(1) or dm.group(2)
        dates.append(pub)
        ddl = DL_DEADLINE_RE.search(whole)
        agg = AGG_CHANNEL_RE.search(whole)
        doc_type = (agg.group(1) if agg else channel_label).strip()
        status = "变更公告" if "[变更公告]" in whole else ("报名结束" if "[报名结束]" in whole else "正在报名")
        records.append({
            "title": title.strip(),
            "publish_date": pub,
            "record_key": nid,
            "detail_url": BASE + url,
            "doc_type": doc_type,
            "channel": channel_key,
            "dl_deadline": ddl.group(1) if ddl else "",
            "status_tag": status,
        })
    return records, (min(dates) if dates else None)


def fetch_channel(client: CnncecpClient, channel_key: str, df, dt, fetch_time: str) -> list:
    """单栏目翻页：倒序滚到窗口外即停（本页最早日期 < 窗口下沿即停）。
    聚合页首页 1.7MB 含整页缓存菜单，翻页 index_N 从第 2 页起 URL 同构。"""
    label = CHANNELS[channel_key]
    records, seen = [], set()
    pages_stat = []
    for page in range(1, MAX_PAGES + 1):
        page_url = f"{BASE}{channel_key}/index.jhtml" if page == 1 else f"{BASE}{channel_key}/index_{page}.jhtml"
        st, _, body = client.req(page_url)
        if st != 200:
            raise RuntimeError(f"中核列表页 {page_url} HTTP {st}，链路中止")
        html = body.decode("utf-8", "ignore")
        if "freemarker" in html.lower():
            raise RuntimeError(f"中核列表页 {page_url} 返回 FreeMarker 错误页，链路中止")
        page_recs, oldest = parse_list_page(html, channel_key, label, is_agg=(channel_key in ("/zhzbxx", "/zhfzbxx")))
        in_window = 0
        for rec in page_recs:
            pub = parse_date(rec["publish_date"])
            if pub is None or not (df <= pub <= dt):
                continue
            if rec["record_key"] in seen:
                continue
            seen.add(rec["record_key"])
            rec["source_site"] = SITE_NAME
            rec["fetch_time"] = fetch_time
            records.append(rec)
            in_window += 1
        pages_stat.append({"page": page, "rows": len(page_recs), "oldest": oldest,
                           "in_window_cum": len(records)})
        print(f"  中核 {channel_key} 第{page}页 {len(page_recs)}条 本页最早{oldest} 窗口内累计 {len(records)}",
              flush=True)
        # 倒序滚页：本页最早日期已早于窗口下沿 → 后续页更早，停止
        if oldest and oldest < df.isoformat():
            break
        if not page_recs:
            break
        time.sleep(PAGE_SLEEP)
    return records


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内三路栏目全量公告（列表抓取型不做词匹配）。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    client = CnncecpClient()
    all_records = []
    for channel_key in CHANNELS:
        got = fetch_channel(client, channel_key, df, dt, fetch_time)
        print(f"  中核 {channel_key} 窗口内 {len(got)} 条", flush=True)
        all_records.extend(got)
    # 跨栏目去重（聚合页与子栏目页会重叠，record_key 全站唯一）
    merged, seen = [], set()
    for rec in all_records:
        if rec["record_key"] in seen:
            continue
        seen.add(rec["record_key"])
        merged.append(rec)
    print(f"  中核 stats：窗口内去重合计 {len(merged)} 条", flush=True)
    return merged


def fetch_detail_text(record_key: str) -> str:
    """详情页正文（供人工核验/后续 enrich 扩展）。扫描图片型 PDF 站点，
    返回详情页 HTML 的纯文本骨架（标题+发布时间+PDF 地址）；PDF 正文需多模态读图。"""
    client = CnncecpClient()
    html = fetch_detail_html(client, f"/xzbgg/{record_key}.jhtml")
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "lxml")
    title = soup.find("h1")
    pub = re.search(r"发布时间[：:]\s*([\d\-]+ [\d:]+)", soup.get_text(" ", strip=True))
    pdf_m = re.search(r'src="([^"]*viewer_cms\.html\?file=[^"]+)"', html)
    pdf_url = ""
    if pdf_m:
        pdf_url = urllib.parse.unquote(pdf_m.group(1).split("file=", 1)[1])
    lines = [title.get_text(strip=True) if title else "",
             f"发布时间：{pub.group(1) if pub else '未公布'}",
             f"公告PDF：{pdf_url}"]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date-from", required=True, help="起始日期 YYYY-MM-DD")
    parser.add_argument("--date-to", required=True, help="结束日期 YYYY-MM-DD")
    parser.add_argument("--out", default="records.json", help="结果输出路径")
    args = parser.parse_args()
    records = fetch(args.date_from, args.date_to)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=1)
    print(f"{SITE_NAME}：抓到 {len(records)} 条 → {args.out}")


if __name__ == "__main__":
    main()
