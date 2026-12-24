# -*- coding: utf-8 -*-
# 国家管网集团数字供应链平台（iscm.pipechina.com.cn:8443）适配器
# —— 列表抓取型（A型，纯 HTTP，零浏览器依赖），六栏目三路路由
#
# 站点侦察结论（2026-12-21/22 探针实测，证据见 /tmp/pipe_probe3~7.json）：
#   1. 【A型实锤】两组列表接口均可匿名直调、日期参数真过滤：
#      a) 非招标类栏目 POST /user/out/manage/notice/selectNotice
#         请求体 {"pageNo","pageSize","categoryId","status":"1",
#                "beginCreateTime":"YYYY-MM-DD HH:MM:SS","endCreateTime":"...","title":""}
#         行主键 id（自增整数）+ businessId，发布时间 releaseTime="2026-12-21 10:40:14"。
#      b) 招标类栏目(1/2/3/13/14) POST /user/out/manage/notice/selectNoticeForBid
#         请求体同壳但日期参数是毫秒时间戳 {"releaseStartTime":ms,"releaseEndTime":ms}
#         （服务端按 createTime 过滤：cat=13 样本 createTime=2026-12-12 在 12-14~21
#          窗口外返回 recordsTotal=0，口径吻合）。
#         行主键：id=null、releaseTime=null，唯一键=businessId（19位雪花），
#         发布时间在 createTime 字段；content 字段内嵌 HTML 转义的 iframe，
#         src 指向真实详情页 trade-info-detail-push?id=<businessId>&noticeType=<nt>。
#   2. 【三路路由】（2026-12-22 用户拍板）：
#      route=main   → cat=4 采购公告、cat=1 招标公告：走 15 词命中 + 规则初审两道门，
#                     准入写主表、剔除写剔除表（与全站一致）。
#      route=change → cat=13 变更公告、cat=14 异常公告：绕过两道门直达
#                     「变更｜终止公告」通知表（栏目本身即状态分类）。
#      route=result → cat=2 中标候选人公示、cat=3 中标结果公告：绕过两道门直达
#                     「结果公告」表。
#   3. 【栏目体系】1招标公告/2中标候选人公示/3中标结果公告/4采购公告/
#      13变更公告(招标)/14异常公告（近一周实测：70/139/142/23/1/12 条）。
#   4. 【详情结构】列表行 sysType 对招标类栏目语义反转（"2"=电子招标系统推送），
#      详情分流依据改用 content iframe 的 noticeType 参数（实测映射）：
#      cat=1→noticeType=1 → data.biddingNotice（133字段+公告PDF直链OBS预签名）
#      cat=13→noticeType=2 → data.biddingChangeNotice（65字段，变更内容在
#             changeContent/newBiddingChangeInfoVo，新截止=newBidEndTime毫秒）
#      cat=2→noticeType=3 → data.bidCandidateAnnounce（59字段，候选人名单
#             winBidCandidateList[].bidderName/quotedPrice元）
#      cat=3→noticeType=4 → data.bidResultAnnounce（53字段，中标人
#             bidderForPlatFormDTOList[].bidderName/winBidPrice元）
#      cat=14→noticeType=5 → data.tenderExceptionNotice（42字段，失败原因在
#             content 文本字段）
#      cat=4 行仍按 sysType 分流：sysType=6→getByTradeId(nt=1)；
#      sysType=2→本站 /nonbidding/purchase/apply/getAnnouncement（8位businessId）。
#      全部接口无需登录、无验证码。
#   5. 【无反爬】以上接口 curl 无 Cookie 直连全通（连打多次无验证码无频控）；
#      本站是常规 Tomcat/Spring 网关。仍保持 1.2 秒页间隔、详情补全 0.2 秒间隔。
#   6. record_key：非招标类="{id}|{businessId}"；招标类 id 为 null，直接用 businessId。
import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO_ROOT)
from common.date_utils import parse_date  # noqa: E402

SITE_NAME = "国家管网集团数字供应链平台"
BASE = "https://iscm.pipechina.com.cn:8443"
PORTAL_BASE = "https://iscmdzzb.pipechina.com.cn:8081"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
PAGE_SIZE = 20          # 站方接口默认每页 20 条（前端写死，按站方前端同款参数走）
MAX_PAGES = 60          # 单栏目单窗口翻页上限（周窗约 140 条=8 页，60 页余量充足）
PAGE_SLEEP = 1.2        # 列表页间间隔秒
DETAIL_SLEEP = 0.2      # 详情补全间隔秒
REQ_TIMEOUT = 40        # 单请求超时秒

# 抓取范围（2026-12-22 用户拍板：1 补进主线；13/14 直达通知表；2/3 直达结果表）
# 键=categoryId，值=(中文名, route)。
CHANNELS = {
    1: ("招标公告", "main"),
    2: ("中标候选人公示", "result"),
    3: ("中标结果公告", "result"),
    4: ("采购公告", "main"),
    13: ("变更公告(招标)", "change"),
    14: ("异常公告", "change"),
}
BID_CHANNELS = (1, 2, 3, 13, 14)   # 招标类走 selectNoticeForBid（毫秒时间戳参数）

# 招标类栏目 → 详情接口 getByTradeId 的 noticeType 参数（2026-12-22 探针实测）
BID_NOTICE_TYPE = {1: "1", 13: "2", 2: "3", 3: "4", 14: "5"}
# noticeType → getByTradeId data 里的公告挂载对象字段名
TRADE_OBJ_BY_NT = {
    "1": "biddingNotice", "2": "biddingChangeNotice",
    "3": "bidCandidateAnnounce", "4": "bidResultAnnounce",
    "5": "tenderExceptionNotice",
}


def _post_json(url: str, body: dict) -> dict:
    """POST JSON 并解析响应（fast-fail：非 200 或 respCode != 0000 就地崩溃）。"""
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json",
        "User-Agent": UA,
        "Referer": f"{BASE}/tenderannouncement.html?tab=4",
        "Origin": BASE,
    })
    try:
        with urllib.request.urlopen(req, timeout=REQ_TIMEOUT) as resp:
            if resp.status != 200:
                raise RuntimeError(f"国家管网接口 {url} HTTP {resp.status}，链路中止")
            payload = json.loads(resp.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"国家管网接口 {url} HTTP {e.code}：{e.read()[:200]!r}，链路中止") from e
    if payload.get("respCode") != "0000":
        raise RuntimeError(f"国家管网接口 {url} respCode={payload.get('respCode')} "
                           f"respDesc={payload.get('respDesc')}，链路中止")
    return payload


def _get_json(url: str) -> dict:
    """GET JSON（电子招标网关），非 200 就地崩溃。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Referer": f"{PORTAL_BASE}/web-portal/index.html",
    })
    with urllib.request.urlopen(req, timeout=REQ_TIMEOUT) as resp:
        if resp.status != 200:
            raise RuntimeError(f"国家管网详情接口 {url} HTTP {resp.status}，链路中止")
        return json.loads(resp.read().decode("utf-8", "ignore"))


def _parse_iframe(content) -> dict:
    """列表行 content 是 HTML 转义字符串，提取内嵌 iframe 的 src/id/noticeType。"""
    text = html.unescape(str(content or ""))
    m = re.search(r'src="([^"]+)"', text)
    if not m:
        return {}
    src = m.group(1)
    mid = re.search(r"[?&]id=(\d+)", src)
    mnt = re.search(r"[?&]noticeType=(\d+)", src)
    return {"src": src, "id": mid.group(1) if mid else "",
            "notice_type": mnt.group(1) if mnt else ""}


def _fmt_wan(price) -> str:
    """元 → 万元文本（两位以内小数；空/0 返回空串）。"""
    if price in (None, "", 0):
        return ""
    try:
        wan = round(float(price) / 10000.0, 2)
    except (TypeError, ValueError):
        return ""
    return str(int(wan)) if wan == int(wan) else str(wan)


def _fmt_ms(ms) -> str:
    """毫秒时间戳 → 北京时间文本。"""
    if not ms:
        return ""
    return datetime.fromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d %H:%M")


def _get_trade(bid: str, notice_type: str) -> dict:
    """调电子招标 getByTradeId，返回公告挂载对象（success=False 返回空 dict）。"""
    payload = _get_json(
        f"{PORTAL_BASE}/api/saas-portal/noauth/trans/trade/getByTradeId"
        f"?id={bid}&noticeType={notice_type}")
    if not payload.get("success"):
        return {}
    data = payload.get("data") or {}
    obj_key = TRADE_OBJ_BY_NT.get(str(notice_type))
    if obj_key:
        return data.get(obj_key) or {}
    # 未知子类型兜底（如 nt=8 候选人公示的变更公告）：取唯一非空挂载对象
    for key in TRADE_OBJ_BY_NT.values():
        obj = data.get(key)
        if isinstance(obj, dict) and obj:
            return obj
    return {}


def _detail_bid(bid: str) -> str:
    """通路 a（noticeType=1 招标公告 / cat=4 sysType=6）：biddingNotice → 正文骨架。"""
    bn = _get_trade(bid, "1")
    if not bn:
        return "详情接口返回失败或无数据"
    lines = [str(bn.get("noticeName") or bn.get("businessName") or "")]
    for label, key in [
        ("项目编号", "purchaseProjectCode"), ("采购方式", "purchaseModeName"),
        ("采购模式", "purchasePatternName"), ("项目类型", "purchaseProjectTypeName"),
        ("采购人", "tendererName"), ("联系人", "contactPerson"),
        ("联系电话", "contactNumber"), ("代理机构", "tenderAgencyName"),
        ("代理联系人", "agencyContactPerson"), ("代理电话", "agencyContactNumber"),
        ("项目概况", "projectOverview"), ("采购范围", "biddingScope"),
        ("资格要求", "qualificationRequirement"),
    ]:
        v = bn.get(key)
        if v:
            lines.append(f"{label}：{v}")
    for f in bn.get("remarksFileDtoList") or []:
        lines.append(f"公告附件：{f.get('fileName')}")
    return "\n".join(lines)


def _detail_trade_text(bid: str, notice_type: str) -> str:
    """招标类其余四型（nt=2 变更/3 候选人/4 结果/5 异常）→ 正文骨架纯文本。"""
    bn = _get_trade(bid, notice_type)
    if not bn:
        return "详情接口返回失败或无数据"
    lines = [str(bn.get("noticeName") or bn.get("businessName")
                 or bn.get("exceptionName") or "")]
    for label, key in [
        ("项目编号", "purchaseProjectCode"), ("项目名称", "purchaseProjectName"),
        ("采购方式", "purchaseModeName"), ("采购模式", "purchasePatternName"),
        ("项目类型", "purchaseProjectTypeName"), ("采购人", "tendererName"),
        ("联系人", "contactPerson"), ("联系电话", "contactNumber"),
        ("代理机构", "tenderAgencyName"), ("代理联系人", "agencyContactPerson"),
        ("代理电话", "agencyContactNumber"), ("项目概况", "projectScale"),
    ]:
        v = bn.get(key)
        if v:
            lines.append(f"{label}：{v}")
    nt = str(notice_type)
    if nt == "3":
        for c in bn.get("winBidCandidateList") or []:
            wan = _fmt_wan(c.get("quotedPrice"))
            price = f"（报价 {wan} 万元）" if wan else ""
            lines.append(f"中标候选人：{c.get('bidderName')}{price}")
    if nt == "4":
        for b in bn.get("bidderForPlatFormDTOList") or []:
            wan = _fmt_wan(b.get("winBidPrice"))
            price = f"（中标价 {wan} 万元）" if wan else ""
            lines.append(f"中标人：{b.get('bidderName')}{price}")
    if nt == "2":
        new_end = _fmt_ms(bn.get("newBidEndTime"))
        if new_end:
            lines.append(f"变更后响应递交截止：{new_end}")
    if nt == "5":
        content = str(bn.get("content") or "").strip()
        if content:
            lines.append(f"异常说明：{content[:300]}")
    for f in bn.get("remarksFileDtoList") or []:
        lines.append(f"公告附件：{f.get('fileName')}")
    return "\n".join(lines)


def _detail_nonbid(bid: str) -> str:
    """通路 b（cat=4 sysType=2）：本站 home/portal getAnnouncement → 正文骨架。"""
    payload = _post_json(f"{BASE}/nonbidding/purchase/apply/getAnnouncement", {"id": bid})
    d = payload  # respCode 已在 _post_json 校验为 0000
    lines = [str(d.get("projectName") or d.get("proposalName") or "")]
    for label, key in [
        ("项目编号", "proposalCode"), ("所属组织", "ownerOrgName"),
        ("最高限价(元)", "limitPrice"), ("估算总价(分)", "estimatedTotalPrice"),
        ("采购范围", "bidScope"), ("项目描述", "projectDesc"),
        ("资格要求", "credenRequire"), ("文件获取截止", "fileDownEndTime"),
        ("响应递交截止", "deadlineTime"), ("开启时间", "openBidTime"),
        ("开启地点", "openBidAddr"), ("联系人", "contact"), ("联系电话", "contactNo"),
        ("交货期限", "deliveryDate"),
    ]:
        v = d.get(key)
        if v not in (None, ""):
            lines.append(f"{label}：{v}")
    return "\n".join(lines)


def fetch_detail_text(record_key: str, sys_type: str = "", notice_type: str = "") -> str:
    """详情正文纯文本（供人工核验）。分流依据：
    1) 招标类栏目行自带 notice_type（content iframe 实值）→ 电子招标对应公告对象；
    2) 其余按 sysType（cat=4：sysType=6→电子招标招标公告，sysType=2→非招标门户）。"""
    bid = record_key.split("|")[-1]
    if notice_type in TRADE_OBJ_BY_NT:
        return _detail_trade_text(bid, notice_type)
    if sys_type == "6" or (not sys_type and len(bid) == 19):
        return _detail_bid(bid)
    return _detail_nonbid(bid)


def detail_fields(record_key: str, notice_type: str, channel: str = "") -> dict:
    """route=change/result 记录的结构化字段提取（供通知表/结果表写表脚本填列）。
    返回 {buyer, agent, win_price_wan, winners, extra}；接口未返回时留空串，
    并带 detail_error 说明（栏目公告存在下架/权限差异属正常数据态，不中断链路）。"""
    bid = record_key.split("|")[-1]
    out = {"buyer": "", "agent": "", "win_price_wan": "", "winners": "", "extra": ""}
    bn = _get_trade(bid, notice_type)
    if not bn:
        out["detail_error"] = "详情接口未返回结构化数据"
        return out
    out["buyer"] = str(bn.get("tendererName") or "")
    out["agent"] = str(bn.get("tenderAgencyName") or "")
    nt = str(notice_type)
    if nt in ("3", "8"):   # 中标候选人公示（含候选人变更公告 nt=8）：第一候选人作中标价格参考
        cands, prices = [], []
        for c in bn.get("winBidCandidateList") or []:
            name = str(c.get("bidderName") or "").strip()
            if not name:
                continue
            wan = _fmt_wan(c.get("quotedPrice"))
            cands.append(f"{name}（报价 {wan} 万元）" if wan else name)
            if wan:
                prices.append(wan)
        if cands:
            out["extra"] = "中标候选人：" + "、".join(cands[:3])
        out["win_price_wan"] = prices[0] if prices else ""
    elif nt == "4":   # 中标结果公告
        winners, prices = [], []
        for b in bn.get("bidderForPlatFormDTOList") or []:
            name = str(b.get("bidderName") or "").strip()
            if name:
                winners.append(name)
            wan = _fmt_wan(b.get("winBidPrice"))
            if wan:
                prices.append(wan)
        out["winners"] = "、".join(winners)
        out["win_price_wan"] = prices[0] if prices else ""
        if out["winners"]:
            out["extra"] = f"中标人：{out['winners']}"
    elif nt == "2":   # 变更公告
        new_end = _fmt_ms(bn.get("newBidEndTime"))
        parts = []
        if new_end:
            parts.append(f"变更后响应递交截止：{new_end}")
        doc_end = _fmt_ms(bn.get("newTenderDocGetEndTime"))
        if doc_end:
            parts.append(f"变更后文件获取截止：{doc_end}")
        out["extra"] = "；".join(parts)
    elif nt == "5":   # 异常公告（招标失败说明）
        content = str(bn.get("content") or "").strip()
        if content:
            out["extra"] = f"异常说明：{content[:160]}"
    scale = str(bn.get("projectScale") or "").strip()
    if scale:
        out["extra"] = (out["extra"] + f"；项目概况：{scale[:100]}").lstrip("；")
    return out


def _fetch_category(cat_id: int, label: str, route: str, df, dt, fetch_time: str) -> list:
    """单栏目按日期窗口翻页（接口服务端真过滤 + 本地窗口双保险）。"""
    records, seen = [], set()
    is_bid = cat_id in BID_CHANNELS   # 招标类走 selectNoticeForBid
    url = (f"{BASE}/user/out/manage/notice/selectNoticeForBid" if is_bid
           else f"{BASE}/user/out/manage/notice/selectNotice")
    for page in range(1, MAX_PAGES + 1):
        if is_bid:
            # 招标类日期参数是毫秒时间戳（服务端按 createTime 过滤）
            begin_ms = int(datetime(df.year, df.month, df.day, 0, 0, 0).timestamp() * 1000)
            end_ms = int(datetime(dt.year, dt.month, dt.day, 23, 59, 59).timestamp() * 1000)
            body = {"pageNo": page, "pageSize": PAGE_SIZE, "categoryId": cat_id,
                    "status": "1", "releaseStartTime": begin_ms,
                    "releaseEndTime": end_ms, "title": ""}
        else:
            body = {"pageNo": page, "pageSize": PAGE_SIZE, "categoryId": cat_id,
                    "status": "1",
                    "beginCreateTime": f"{df.isoformat()} 00:00:00",
                    "endCreateTime": f"{dt.isoformat()} 23:59:59",
                    "title": ""}
        payload = _post_json(url, body)
        rows = payload.get("rows") or []
        records_total = payload.get("recordsTotal") or 0
        if page == 1:
            print(f"  国家管网 [{label}] 窗口内总数 recordsTotal={records_total}", flush=True)
        if not rows:
            break
        oldest = None
        for row in rows:
            # 招标类行 releaseTime=null，发布时间在 createTime
            pub_raw = str(row.get("releaseTime") or row.get("createTime") or "")
            pub = parse_date(pub_raw)
            if pub is None or not (df <= pub <= dt):
                continue
            # 招标类行 id=null，唯一键=businessId；非招标类="{id}|{businessId}"
            rid = str(row.get("id") or "")
            bid = str(row.get("businessId") or "")
            key_id = rid or bid
            if not key_id or key_id in seen:
                continue
            seen.add(key_id)
            iframe = _parse_iframe(row.get("content"))
            notice_type = (iframe.get("notice_type")
                           or BID_NOTICE_TYPE.get(cat_id, ""))
            detail_url = (iframe.get("src") if iframe.get("src")
                          else f"{BASE}/detail.html?pageType=5&tab={cat_id}&index={rid}")
            records.append({
                "title": str(row.get("title") or "").strip(),
                "publish_date": pub.isoformat(),
                "record_key": f"{rid}|{bid}" if rid and bid else key_id,
                "detail_url": detail_url,
                "doc_type": label,
                "channel": str(cat_id),
                "route": route,
                "notice_type": notice_type,
                "sys_type": str(row.get("sysType") or ""),
                "source_site": SITE_NAME,
                "fetch_time": fetch_time,
            })
            if oldest is None or pub_raw < oldest:
                oldest = pub_raw
        print(f"  国家管网 [{label}] 第{page}页 {len(rows)}条 本页最早{oldest} "
              f"窗口内累计 {len(records)}", flush=True)
        total_pages = (records_total + PAGE_SIZE - 1) // PAGE_SIZE
        if page >= total_pages:
            break
        time.sleep(PAGE_SLEEP)
    return records


def fetch(date_from: str, date_to: str) -> list:
    """抓取 [date_from, date_to] 窗口内六栏目全量（列表抓取型不做词匹配）。
    每条记录带 route 标签（main/change/result），供 run_pipeline 三路分流写表。"""
    df = date.fromisoformat(date_from)
    dt = date.fromisoformat(date_to)
    fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    all_records = []
    for cat_id, (label, route) in CHANNELS.items():
        got = _fetch_category(cat_id, label, route, df, dt, fetch_time)
        print(f"  国家管网 [{label}] 窗口内 {len(got)} 条", flush=True)
        all_records.extend(got)
    print(f"  国家管网 stats：窗口内合计 {len(all_records)} 条", flush=True)
    return all_records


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
