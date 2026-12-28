# cityinv-adapter-hub · 全国城投标讯网站适配器仓库

一个仓库装下所有网站的抓取适配器。每个网站一个目录，各自带定时任务；进站和翻页的代码各写各的，其余环节全部共用 `common/` 里的同一套代码。

## 目录结构

```
cityinv-adapter-hub/
├── common/                  ← 公用代码（所有适配器共享，改一处全体生效）
│   ├── browser_env.py         浏览器启动环境（无头优先、防检测、自动回退）
│   ├── match_keywords.py      15 词关键词命中 + 日期窗口过滤
│   ├── screen_rule_engine.py  规则初审引擎（R1–R4 二态分流：准入 / 剔除）
│   ├── verify_sheet_rows.py   写表闸门（命中 0 就写 0 条，越权写入就地拦截）
│   ├── smart_sheet_write.py   主表「抓取线索」唯一写表入口
│   ├── cull_sheet_write.py    剔除表「AI剔除线索」写表入口
│   ├── subsheet_route.py      子表分流统一出口（结果公告/变更终止公告，doc_type 驱动）
│   └── record_builder_example.py  44 列字段映射样例
├── adapters/                ← 各网站适配器（每站一个目录）
│   ├── china_mobile/          中国移动采购与招标网（页内调接口，无头优先）
│   ├── china_telecom/         中国电信阳光采招网（三类型栏目逐个翻页）
│   ├── cfcpn/                 金采网（表单接口 + 频控退避：8s 间隔/命中等 65s）
│   ├── cez/                   诚E招（服务端渲染列表页正则解析）
│   ├── china_unicom/          中国联通采购与招标网（瑞数防护：普通 Chrome + CDP 挂载）
│   ├── zjzc/                  浙江政府采购网（政采云政府版，页内 fetch 过阿里云 WAF）
│   ├── szecp/                 华润守正采购交易平台（EdgeOne WAF：三档递进过挑战）
│   ├── abc/                   中国农业银行·农银e采平台（Vue SPA，无 WAF 无头直过）
│   ├── ygcg/                  深圳阳光采购平台（服务端渲染+页内 fetch，无 WAF）
│   ├── ccgp/                  中国政府采购网（PS-XNN WAF：真实 Chrome + CDP 挂载）
│   ├── ggzy/                  全国公共资源交易平台（32 省分片抓，无 WAF）
│   ├── tobacco/               中烟电子采购平台（静态 HTML，无 WAF）
│   ├── sinochem/              中化数字化采购平台（Vue SPA + 页内 fetch，接口免登录）
│   ├── chinapost/             中国邮政集团官网（lucene 全文搜索接口，15 词逐词搜）
│   ├── chinalife/             中国人寿集中采购平台（JSON 接口 :8067，列表带正文）
│   ├── ymzec/                 云梦泽/中国石油采购与招标网（pageEs 接口直调，无 WAF）
│   ├── china_tender/          中国通用招标网（静态 HTML 栏目翻页，无 WAF）
│   ├── guizhou_ztb/           贵州省招标投标公共服务平台（HTTP 接口直调，15 词逐词搜）
│   ├── china_railway/         国铁采购平台 cg.95306（ES 接口直调，mhId 轮换过频控）
│   ├── qyzc/                  黔云招采电子招标采购交易平台（pageEs 接口直调，无 WAF）
│   ├── jszbcg/                江苏招标采购服务平台（双数据池逐词搜，无头浏览器）
│   └── _template/             标准模板：复制一份改两个文件即可接新站
│       ├── fetch.py           ★ 各站专属：进站、翻页、字段提取
│       └── run_pipeline.py    全链路 runner（复制时改 SITE_NAME 即可）
└── .github/workflows/       ← 定时任务（每站一个文件，时间错峰）
    ├── china-mobile.yml       北京时间每天 20:00
    ├── china-telecom.yml      北京时间每天 20:10
    ├── cfcpn.yml              北京时间每天 20:20（超时 60 分钟，频控链路耗时长）
    ├── cez.yml                北京时间每天 20:30
    ├── china-unicom.yml       北京时间每天 20:40（xvfb 虚拟显示器跑有头 Chrome）
    ├── zjzc.yml               北京时间每天 20:50
    ├── szecp.yml              北京时间每天 21:00（xvfb 虚拟显示器，EdgeOne 挑战等待）
    ├── abc.yml                北京时间每天 21:10
    ├── ygcg.yml               北京时间每天 21:20
    ├── ccgp.yml               定时已撤（2026-12-16，机房 IP 被 PS-XNN 屏蔽），仅留手动触发
    ├── tobacco.yml            定时已撤（2026-12-16，站点仅境内可达），仅留手动触发
    ├── sinochem.yml           北京时间每天 21:30
    ├── ggzy.yml               北京时间每天 21:40
    ├── chinapost.yml          北京时间每天 21:50
    ├── chinalife.yml          北京时间每天 22:10
    ├── ymzec.yml              北京时间每天 22:20
    ├── china-tender.yml       北京时间每天 22:30
    ├── guizhou-ztb.yml        北京时间每天 22:40
    ├── china-railway.yml      北京时间每天 22:50
    ├── qyzc.yml               北京时间每天 23:00
    ├── jszbcg.yml             北京时间每天 23:10
    ├── adapter-template.yml   workflow 模板
    └── keepalive.yml          每周自动 commit，防止 60 天不活动被停用
```

## 已接入站点

| 站点 | 目录 | 抓取方式 | 定时（北京时间） | 状态 |
|---|---|---|---|---|
| 中国移动采购与招标网 | `adapters/china_mobile` | 页内 fetch 调 `/api-b2b/.../queryList` | 每天 20:00 | 2026-12-14 云上端到端全绿 |
| 中国电信阳光采招网 | `adapters/china_telecom` | 页内 fetch 调 `/portal/.../queryListNew`，e2no/xi9s/e3erht 三栏目 | 每天 20:10 | 2026-12-14 dry-run 通过 |
| 金采网 | `adapters/cfcpn` | 页内 fetch 调 `/jcw/.../dataNoticeList`，四栏目，频控退避 | 每天 20:20 | 2026-12-14 dry-run 通过 |
| 诚E招 | `adapters/cez` | 服务端渲染列表页，正则解析日期块+标题块 | 每天 20:30 | 2026-12-14 dry-run 通过 |
| 中国联通采购与招标网 | `adapters/china_unicom` | 普通 Chrome + CDP 挂载（瑞数只认非自动化启动的浏览器），页内 fetch 直调 `getAnnoList` 按标题搜索，15 词逐词搜索 + 去重，搜索覆盖全历史按 createDate 本地窗口过滤 | 每天 20:40 | 2026-12-17 改造为逐词搜索型后云端验证绿勾（run 49974679926：当日窗口真实命中 0 如实报 0，接口异常 0 次；旧列表法云端只能拿第 1 页 10 条已废弃） |
| 浙江政府采购网 | `adapters/zjzc` | 政采云政府版（siteId=110），页内 fetch 调 `/portal/category` 过阿里云 WAF，五栏目，跨栏目按 record_key 去重 | 每天 20:50 | 2026-12-14 本机全链路真跑通过（344 条/命中 1 与复测一致） |
| 华润守正采购交易平台 | `adapters/szecp` | 页内 fetch 调 `/rcms-external-rest/content/getSZExtData`，八栏目；EdgeOne WAF 挑战无头/移屏有头必拦，第三档可见窗口自动点复选框，Cookie 落档案后续直过 | 每天 21:00 | 2026-12-14 深夜可见窗口跑通 1567 条；xvfb 云端表现待实测 |
| 中国农业银行·农银e采平台 | `adapters/abc` | Vue SPA 页内 fetch 调 `/gateway/puc/portalMessage/queryInviteMessageForEie`，毫秒时间戳服务端真过滤，只抓招标(资审)公告，详情 URL 直链可拼 | 每天 21:10 | 2026-12-14 窗口 25 条全直链，无 WAF 无头一次过 |
| 深圳阳光采购平台 | `adapters/ygcg` | 页内 fetch 调 `/api/v1/trade/content/page`（channelId=4161），只抓公告类型=采购公告，发布时间服务端真过滤，详情 URL 直链可拼 | 每天 21:20 | 2026-12-14 窗口 276 条命中 1（深圳联交所短信服务），无 WAF 无头一次过 |
| 中国政府采购网 | `adapters/ccgp` | 真实 Chrome + CDP 挂载过 PS-XNN WAF（无开放接口，bxsearch 搜标题 HTML 结果页解析），15 词逐词搜索 + 去重，站点固定近 7 天窗口本地过滤日期 | 云端定时已撤 | 2026-12-16 放弃云端班次：PS-XNN 屏蔽 GitHub 机房 IP 段（首页两次被拦 fast-fail），云端无解；适配器保留，本机链路可用 |
| 全国公共资源交易平台 | `adapters/ggzy` | 页内 fetch 调 `/information/pubTradingInfo/getTradList`，只抓省平台来源交易公告（DEAL_STAGE=0001），时间区间服务端真过滤，32 省代码分片抓绕开 total 千条封顶，详情 URL 响应自带直链 | 每天 21:40 | 2026-12-15 本机真跑通过；829 验证码/800 频繁出现即如实中止 |
| 中烟电子采购平台 | `adapters/tobacco` | 服务端渲染静态 HTML（与诚E招同构），只抓「招标公告」栏目 /zbNotice/，翻页按最早日期截断，详情页静态直链 | 云端定时已撤 | 2026-12-16 云端实测两次（域名海外 DNS 无记录 + 服务器仅境内可达，DNS 预解析绕过第一层后连接仍 45s 超时），放弃云端班次；本机链路可用（12-15 窗 42 条 dry-run 通过，八天窗 316 条命中 0） |
| 中化数字化采购平台 | `adapters/sinochem` | Vue SPA 页内 fetch 调 `/sinochem-scm/.../queryPageList`（免登录），只抓采购公告栏 Bid-01+UnBid-01；日期参数服务端无效，倒序翻页本地窗口过滤，翻到窗口起始日即停，详情 URL 直链可拼 | 每天 21:30 | 2026-12-16 本机 dry-run 487 条全链路通过；云端触发测试绿勾（run 49722108920：275 条/命中 0 如实报 0/链路完成/企微授权正常），服务器对海外 IP 放行 |
| 中国邮政集团官网 | `adapters/chinapost` | 无 WAF；页内 fetch 调站方 lucene 全文搜索接口（guanli.chinapost.com.cn，跨域同款页面 JS 通路带 Cookie），15 词逐词搜索，高亮标签清洗，倒序翻页按 ctime 本地窗口过滤，多词命中按详情 URL 去重 | 每天 21:50 | 2026-12-16 本机 dry-run 12-09~16 八天窗 11 条命中全链路通过（短信 1/阅信 2/验证码 8，R4 全剔合理），详情补全抽字段 27 个；域名海外 DNS 有记录（CDN 多节点） |
| 中国人寿集中采购平台 | `adapters/chinalife` | 服务端渲染+页内 fetch 调 `/ocps/anncmnt/.../queryContentPage`（JSON 免登录，特殊端口 8067），只抓采购公告栏 categoryId=221，15 词逐词搜标题（LIKE 口径），pageSize=100 按 total 翻完即停；列表响应自带详情正文 HTML（剥标签作 list_excerpt）与采购单位/截止时间/采购方式 | 每天 22:10 | 2026-12-16 本机 dry-run 全链路通过（命中 0 为真实结果：全站 1264 条普查业务相关公告 0 条）；域名海外 DNS 有记录（36.112.5.120），HTTPS 200 直过 |
| 云梦泽/中国石油采购与招标网 | `adapters/ymzec` | 无反爬无鉴权 requests 直连优先（浏览器兜底）；关键词搜索型：POST pageEs 传 businessName + 毫秒时间窗服务端真过滤，默认五词（短信/话费/物联网卡/语音线路/验证码），详情 getByTradeId 按类型落位提正文字段 | 每天 22:20 | 2026-12-17 本机实测 12-15~17 窗五词 86 条、15 词命中 2 条初审准入 2；云端班次待首跑验证 |
| 中国通用招标网 | `adapters/china_tender` | 服务端渲染静态 HTML，无 WAF 无验证码；只抓「招标采购公告」栏目 /zbgg/，按日期倒序翻页（每页 12 条），「发布时间：YYYY-MM-DD」本地窗口过滤，详情页静态直链 | 每天 22:30 | 2026-12-17 上云；本机 dry-run 通过；云端班次待首跑验证 |
| 贵州省招标投标公共服务平台 | `adapters/guizhou_ztb` | 纯 HTTP 接口直调零浏览器依赖；15 词逐词搜索型（同联通/邮政），GET /api/trade/search 九参数必须全齐 + region=5200 全省代码（传 all 恒返 0），倒序翻页+本页零入窗早停，详情 /api/trade/GetDetail/{Id} 带重试冷却（服务端偶发超时） | 每天 22:40 | 2026-12-17 上云；本机 dry-run 8 天窗命中 4 准入 2、单日窗命中 0 如实报 0；云端班次待首跑验证 |
| 国铁采购平台 | `adapters/china_railway` | A 列表抓取型：POST elasticSearch/queryProcurementNoticeList 16 参数表单（projBidType=01），startDate/endDate 服务端真过滤；频控 0-0203 按 mhId 记账，每请求轮换 mhId 即过（IP 不拦）；详情 POST indexView 取 noticeContent.notCont | 每天 22:50 | 2026-12-17 上云；本机 dry-run 12-17 窗 380 条命中 5 准入 3 剔 2（南宁局物联网卡×2 准入）；云端班次待首跑验证 |
| 黔云招采电子招标采购交易平台 | `adapters/qyzc` | A 列表抓取型：POST /api/saas-portal/noauth/trans/trade/pageEs，releaseStartTime/EndTime 毫秒时间窗服务端真过滤，businessName 关键词 ES 检索；ES 万条上限（窗口 ≥9500 fast-fail 提示缩窗）；详情 getByTradeId 正文按类型落位，带官方签章 PDF（OSS 预签名 30 分钟） | 每天 23:00 | 2026-12-17 上云；8 天窗全量 1798 条与逐词搜索两法命中一致=6 条短信；云端班次待首跑验证 |
| 江苏招标采购服务平台 | `adapters/jszbcg` | 双数据池逐词搜索型，两池必都搜：工具发布池 PublishBulletins（详情 PublishBulletin/BulletinType/<t>/ID/<hex>，正文 PDF 扫描件混合）+ 系统推送池 HomeTenderBulletin/HomeQulifyBulletin（详情 DataSyncApi/<Type>/id/<数字id> 返回 HTML 全文+结构化截止时间）；两池 id 不通用（hex vs 数字）跨池打详情必 400；预算双口径（总价+单价限价，如 0.032元/条） | 每天 23:10 | 2026-12-17 上云；本机 dry-run 12-16 窗命中 1 准入 1（光大期货三网合一短信通道，预算 0.032元/条 截止 2027-01-12）；云端班次待首跑验证 |
| 中国财经报政采公告 | `adapters/cfen` | TRS 静态站纯 HTTP：列表 /zcgg/index_N.html 翻页 + 详情 trs_editor_view 直出，发布日期本地窗口过滤，doc_type=政采公告 | 每天 22:00 | 2026-12-24 上云；本机 dry-run 12-23~24 两日窗 20 条命中 0 如实报 0；云端班次待首跑验证 |
| 国家石油天然气管网 | `adapters/pipechina` | 纯 HTTP 六栏目直调：招标类 selectNoticeForBid 毫秒时间戳、非招标类 selectNotice 日期串；三路分流（cat=1/4 主线走两道门，cat=13/14 变更澄清直达通知表，cat=2/3 结果直达结果表），4.7 步主线标题碰词兜底分流 | 每天 23:30 | 2026-12-24 上云；本机 dry-run 单日窗 72 条（主线 52/结果 20/变更 0）命中 0 如实报 0，buyer 提字段实证；云端班次待首跑验证 |
| 中银三星人寿官网 | `adapters/samsunglife` | 签名站 UI 翻页型：接口有国密签名网关（纯 HTTP 复刻 401、页内裸 fetch 亦 401），普通 Chrome + CDP Network 域截 contentPageByColumnCode 响应体（total≥100 识别 GW640 包，噪声栏目 total=1/2），UI 点 .ant-pagination-next 翻页，showDate 倒序早停；列表行不可点，detail_url=OSS 附件直链（docx/pdf 匿名直下），enrich 走 oss_doc 通道零浏览器 | 每天 19:40 | 2026-12-24 上云；本机 dry-run 三日窗 5 条命中 0 如实报 0，附件直链 200 实测；云端班次待首跑验证 |
| 天津阳光采购服务平台 | `adapters/tjygcg` | A 列表抓取型纯 HTTP：GET `/cgo-portal-service/biz/full-site-search/anmuas/purchase/notice/page`（tender=true 招标采购页签、keyword 留空、startDate/endDate 服务端真过滤、size=200），publicTime 直出、purchaseNoticeType 映射中文 doc_type；详情 `/biz/purchase/notice/anmuas/details?pkId=` 直出正文，enrich 走 headless 通道 | 每天 19:10 | 2026-12-28 上云；海外 DNS 有记录（123.151.147.67），但云端首跑两次均在第一步抓取 30 秒读超时（机房出口 IP 被拦，同 ccgp/中烟模式，待拍板是否撤云端班次），本机当日窗 59 条正常；本机 dry-run 近三天 57 条命中 0、30 天 2250 条命中 1（R1 成交结果剔除），子表分流零配置跳过 |

已知边界：抓取窗口是「运行当天 0 点至运行时刻」，晚 8 点班次抓当天白天发布的公告，晚 8 点后发布的次日才见。移动/电信的详情 URL 服务端不规则，记录里 `detail_url` 暂用列表页兜底，人工核对时按标题在站内检索。联通站点搜索覆盖全历史（含 2023 年公告），日期过滤在本地按 createDate 做；站方排序并非严格按发布日期分段，翻页早停用「本页零入窗」规则（多翻一页换不漏抓）。浙江政采排除采购意向/意见征询/更正/结果/合同/履约验收/监管公告七类栏目（用户圈选口径）；单栏目超 60 页标记截断。华润守正 EdgeOne 挑战依赖可见窗口渲染，云端 xvfb 虚拟显示器的放行表现待首班实测；挑战 Cookie 持久化在浏览器档案里，一旦通过后续访问直接放行。农银e采只抓招标(资审)公告（messageType=3），变更/中标结果按口径不抓。深圳阳光采购只抓「采购公告」一种公告类型（邀请函/变更/候选人公示/结果公示等不抓）。ccgp 反爬严厉（频繁访问拦截页 + 403 封 IP），请求间隔 8s+、被拦冷却 90s；bxsearch 的时间参数服务端忽略，固定返回近 7 天，日期过滤在本地做；同一公告多关键词命中按详情 URL 去重；云端机房 IP 被 PS-XNN 屏蔽，2026-12-16 起撤销云端定时班次（原因：GitHub Actions 出口 IP 属数据中心段，PS-XNN 对其无条件拦截，冷却重试与 xvfb 真实浏览器均无法改变 IP 归属，云端无解；本机家宽 IP 正常，抓取改由本机链路承担）。ggzy 只抓交易公告不抓成交公示（0002）；触发 829 验证码须人工在页面上过验后重跑（脚本侧无解），已抓记录照常走链路。中烟只抓「招标公告」栏目（变更/中标/结果类公告在其他栏目不抓）；翻页上限 40 页按最早日期截断；站内搜索结果混全部公告类型不作主通路；域名在海外 DNS 无记录、服务器（上海）仅对境内 IP 服务，2026-12-16 起撤销云端定时班次（GitHub 云机器两轮实测：裸连 ERR_NAME_NOT_RESOLVED，国内公共 DNS 预解析写 hosts 后连接仍 45 秒超时，网络层无解；本机境内网络正常，抓取由本机链路承担）。中化只抓采购公告栏（招标采购 Bid-01+非招标采购 UnBid-01），采前预公告/资格预审/变更澄清/终止/中标候选人/采购结果等栏目不抓；日期过滤参数服务端无效，按发布时间倒序翻页+本地窗口过滤（上限 40 页）；接口免登录。邮政、人寿与联通同属「逐词搜索型」站点（与 ccgp 同类）：站点没有「按日期列出全量」的开放通路，只有搜索能翻公告，fetch 返回仅列表层词命中记录、`matched_keywords` 内嵌（词表 import common/match_keywords.py 单一出处）。邮政 lucene 是全文检索（标题+正文都可能命中），列表层命中判定与 match_keywords 同口径（title+list_excerpt 双层），正文才命中的记录不保留；搜索为全站检索含邮储银行/中邮保险等子板块公告，采购相关性由规则初审收敛。人寿只抓「采购公告」栏目（候选人公示/结果公告/变更公告不抓）；搜索范围仅标题（正文词探针 total=0 实测）；正文虽随列表返回，详情补全仍走 enrich 白名单 headless 通道拿实时正文。贵州站 search 接口九参数必须全齐、region 必须传 5200 全省代码（传 all 恒返 0），服务端偶发超时带重试冷却；纯 HTTP 直调无浏览器依赖。国铁采购 pageSize 服务端写死 10，频控 0-0203（滑块验证码）按 mhId 记账——每请求轮换 mhId 即重置（mhId 原理=FingerprintJS visitorId 缓存），0-0203 出现即 fast-fail 中止；enrich 详情补全白名单未含国铁/贵州（剔除记录按列表层透传，白名单随下次 enrich 改动补充）。黔云招采 ES 万条上限：窗口内公告总数 ≥9500 时深翻页报「未知的系统错误」，适配器在此前 fast-fail 提示缩小窗口；noticeType/purchaseMode 查询参数服务端不认（过滤纯前端），类型筛选交给规则初审。江苏招标双数据池（工具发布池 hex id + 系统推送池数字 id）互不通用，跨池打详情必 400；工具发布池正文是 PDF（扫描件混合），文本提取失败时按列表层字段交付；预算双口径：总价与单价限价并存时主展示取总价，单价形态（如 0.032元/条）单独保留在 budget_unit。中国财经报为纯静态站无反爬；条目块按起始标记切分（禁止「起点…最近」圈块，假边界会切出 0 条）。国家管网招标类唯一键 businessId，非招标类 {id}|{businessId}；OBS 附件预签名链接 30 分钟有效（enrich 用时即取即下）。中银三星人寿（2026-12-24 上云）：签名由 umi 拦截器在请求发出前注入，绕过 umi 的页内裸 fetch 不带签名头照旧 401，唯一通路是 UI 翻页让页面自己发请求 + CDP Network 域截响应体；同步 API 的 CDP 事件回调只在调用 Playwright API 时分发，等待循环必须用 page.wait_for_timeout、裸 time.sleep 会把事件永久压在队列里（dry-run 实证踩坑）；GW640 专栏按 total≥100 识别（噪声栏目 total=1/2）；列表行不可点无详情路由，正文全靠 OSS 附件（docx/pdf 匿名直下，enrich 走 oss_doc 通道）；首屏并发多栏目请求（隐私声明/普法合规等），噪声包由 total 识别 + 日期窗口双保险过滤。

## 判别标准：什么进 common，什么留在适配器

一句话：**这段逻辑离开具体网站还能用吗？** 能用就进 `common/`，和网站长相相关的留在适配器目录。

- 进站入口 URL、翻页方式、列表页/详情页字段提取 → 适配器专属
- 关键词命中、规则初审、写表闸门、写表动作、浏览器启动环境、定时配置 → 公用

## 接入一个新网站的完整步骤

1. 复制 `adapters/_template/` 为 `adapters/<站名>/`
2. 改 `fetch.py`：填 SITE_URL，把占位代码换成该站真实的翻页与提取逻辑
   （**记录字段必须带 `doc_type`** = 站方公告类型/栏目名，子表分流依据；
   详情结构化接口可用的站额外产出 `buyer/agent/region/win_price_wan` 字段）
3. 改 `run_pipeline.py`：改 SITE_NAME（两个文件的 SITE_NAME 要一致）
4. 复制 `.github/workflows/adapter-template.yml` 为 `<站名>.yml`，改两处：
   - `schedule.cron`：换成错峰时间（注意 GitHub 用 UTC，北京时间 = UTC + 8）
   - `working-directory`：指向 `adapters/<站名>`
   （4 表接线已在模板内置：MAIN/CULL/NOTIFY/RESULT 四个环境变量照抄即可，
   Secrets 是仓库级一次配置全站共享，新站无需单独建）
5. 本地先 `--dry-run` 跑通，再推上GitHub
6. **详情可达性测试（推 GitHub 前必做，2026-12-21 用户拍板规则）**：
   用真实的一条 `detail_url` 实测三类通道，结果**直接输出给用户拍板**：
   - 纯 HTTP：`curl -s -m 20 -A "<浏览器UA>" "<detail_url>"`，看正文词是否直出；
   - 无头浏览器：`browser_env.open_with_fallback` 开详情页等渲染，看 `inner_text("body")`；
   - 真 Chrome CDP：无头被拦（瑞数/PS-XNN 类）才试这条；本机可用、云上不可用的要标注。
   可达 → 加 `common/enrich_cull_details.py` 的 `DETAIL_SITES` 白名单（选对通道，
   通道与实测结论写进注释）；不可达 → 记录原因（登录墙/付费墙/防护拦截/接口需认证），
   不留「未评估」的新站。顺带把详情正文喂 `extract_fields()` 验证五个字段
   （采购人/代理机构/预算/两个截止）的提取效果；写法特殊的站（散文式时间、
   区间下载等）补专用正则并跑全量回归。列表行内嵌正文全文的站（picc/cfhc 型）
   走 `record_text` 通道，零浏览器零成本。
7. **子表分流核验（2026-12-24 全站推广后新增）**：`--dry-run` 输出里确认
   第 4.5 步子表分流判定符合预期——结果类（候选人公示/中标结果）进
   「结果公告」表、状态类（变更/终止/失败/流标）进「变更｜终止公告」表；
   有样例时把 dry-run 的分流结果贴给用户确认后再推。

## 四表写入链路（新站自动继承，无需额外配置）

| 表 | 写入条件 | 出口脚本 |
|---|---|---|
| 抓取线索（主表） | 15 词命中 + 规则初审准入 | smart_sheet_write.py |
| AI剔除线索 | 规则初审剔除 | cull_sheet_write.py |
| 变更｜终止公告 | 状态类（变更/澄清/终止/流标/失败等，doc_type 优先+标题兜底，剔除记录也收） | subsheet_route.py → notify_sheet_write.py --direct |
| 结果公告 | 结果类（候选人公示/中标结果，绕两道门直达） | subsheet_route.py → result_sheet_write.py |

## 必配的仓库 Secrets（Settings → Secrets and variables → Actions）

| Secret 名 | 内容 |
|---|---|
| `WECOM_MAIN_DOCID` | 主表「抓取线索」所在智能表格 docid |
| `WECOM_CULL_DOCID` | 剔除表「AI剔除线索」所在智能表格 docid |
| `WECOM_NOTIFY_DOCID` | 通知表「变更｜终止公告」所在智能表格 docid（配了才写两张子表；一次配置全站共享） |
| `WECOM_RESULT_DOCID` | 结果表「结果公告」所在智能表格 docid（缺省回退 WECOM_NOTIFY_DOCID，两表同文档时不用配） |
| `WECOM_CREDENTIALS_B64` | 企微 wecom-cli 授权凭证包（base64 编码的 tar.gz，见下节） |
| `CHROME_PATH`（可选） | 本机跑时指定 Chrome for Testing 实体路径；云机器用预装 Chrome，可不填 |

## wecom-cli 云机器授权方式

写表用 `wecom-cli`（npm 包 `@wecom/cli`），授权凭证存在 `~/.config/wecom/`（加密文件 + 密钥）。
凭证可跨机器使用（不绑定硬件），因此云机器的授权流程是：

1. 在**已授权的机器**上打包：`cd ~ && tar czf - .config | base64 > wecom_credentials_b64.txt`
2. 把文件内容整段粘贴到仓库 Secret `WECOM_CREDENTIALS_B64`（粘贴时去掉换行亦可，`base64 -d` 兼容）
3. 各 workflow 的「安装企微写表工具并恢复授权」步骤会自动：装 CLI → 解包到 `~/.config/wecom/` → `wecom-cli auth show --status` 探活
4. Secret 缺失时该步骤打印提示后跳过，抓取/命中/初审照常跑，只有写表步会失败——fast-fail，不静默丢数据

授权过期时（`auth show --status` 返回 unauthorized），在任一机器重新 `wecom-cli auth init --noninteractive`
扫码授权，然后重做第 1–2 步更新 Secret。

## 定时任务的三条硬约束

- **cron 时区是 UTC**：想在北京时间晚上 8 点跑，cron 写 `0 12 * * *`（当天 12 点 UTC）
- **最少间隔 5 分钟**：各站错峰按小时或按天错开即可
- **GitHub 定时任务是尽力而为**：全平台共用一个队列，高峰期会推迟甚至偶尔跳过班次（跳过不补跑）。错峰到非整点、避开 UTC 0 点档可降低概率
- **60 天不活动定时任务会被 GitHub 停用**（公开仓库同样适用）：`keepalive.yml` 每周自动 commit 一次保活，全仓库只需这一份

## 运行环境

- Python 3.11+，依赖见 `requirements.txt`（playwright + chromium）
- GitHub 官方 ubuntu 机器预装 Google Chrome，`common/browser_env.py` 会自动找到

## 数据安全约定

- 本仓库是公开仓库，任何 docid、令牌、账号一律不进代码，只走 Secrets / 环境变量
- 抓取结果（records/screened 等 JSON）不进仓库，已在 `.gitignore` 排除
