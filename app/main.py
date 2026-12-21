"""FastAPI 入口：港股 ESG 智能报告系统 - 数据采集层骨架

启动：
    uvicorn app.main:app --reload --port 8000

文档：
    http://localhost:8000/docs
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from .collectors import (
    hkex_collector,
    hkgov_collector,
    nzdpu_collector,
    sbti_collector,
    sina_esg_collector,
    worldbank_collector,
    yfinance_collector,
)
from .config import settings
from .extractor import extract_kpis_from_pdf, save_kpis
from .reporter import generate_report, save_report
from .schemas import (
    ClientAnalysis,
    CompanyInfo,
    CountryEmission,
    ESGAggregate,
    ESGKPIs,
    ESGReport,
    ESGScore,
    EmissionRecord,
    HKEXReportMeta,
    HKGovIndicator,
    MultiAgencyESG,
    SBTiTarget,
)
from .site_learn import router as learn_router, sitemap_entries
from v2.app.indexnow import KEY as INDEXNOW_KEY
from v2.app.payment.licenses import verify as verify_template_license
from v2.app.payment.routes import router as pay_router
from v2.app.payment.ledger_routes import router as ledger_router
from v2.app.payment.ledger_routes import status_router as ledger_status_router
from v2.app.polish.routes import router as polish_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
app = FastAPI(
    title="HK ESG Report System",
    version="3.0.0",
    description="港股 ESG 数据采集层 (yfinance / NZDPU / HKEX / DATA.GOV.HK / SBTi / 新浪ESG / World Bank)",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
if WEB_DIR.exists():
    app.mount("/ui", StaticFiles(directory=WEB_DIR, html=True), name="ui")

# 学习中心与每日拆解（/learn、/daily）：渲染复用 V2 的 site 模块，
# 但路径挂在主站同域名下，权重在同一站点累积。
app.include_router(learn_router)
# 采集表付费下载（下单 / 查单 / 微信回调）：业务逻辑放 V2，主站只挂路由。
app.include_router(pay_router)
# 订单台账：查询、CSV 导出、微信账单补录与查单核对（ADMIN_TOKEN 保护）。
app.include_router(ledger_router)
app.include_router(ledger_status_router)
# 报告润色版：与 V2 共用同一套路由与授权码。
app.include_router(polish_router)


@app.get("/", include_in_schema=False)
def demo_ui():
    """客户演示界面。"""
    index = WEB_DIR / "index.html"
    if not index.exists():
        raise HTTPException(status_code=404, detail="演示界面未部署（缺少 web/index.html）")
    return HTMLResponse(_with_analytics(index.read_text(encoding="utf-8")))


@app.get("/robots.txt", include_in_schema=False)
def robots_txt(request: Request):
    base = str(request.base_url).rstrip("/")
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n"
        "Disallow: /ui/\n"
        f"Sitemap: {base}/sitemap.xml\n"
    )
    return Response(content=body, media_type="text/plain; charset=utf-8")


@app.get(f"/{INDEXNOW_KEY}.txt", include_in_schema=False)
def indexnow_key_file():
    """IndexNow 站点归属验证：文件名是 key，内容也是 key。"""
    return Response(content=INDEXNOW_KEY, media_type="text/plain; charset=utf-8")


@app.get("/ads.txt", include_in_schema=False)
def ads_txt():
    """AdSense 授权文件：必须能从站点根路径直接访问。"""
    body = f"google.com, pub-{ADSENSE_CLIENT.split('-')[-1]}, DIRECT, f08c47fec0942fa0\n"
    return Response(content=body, media_type="text/plain; charset=utf-8")


@app.get("/sitemap.xml", include_in_schema=False)
def sitemap_xml(request: Request):
    base = str(request.base_url).rstrip("/")
    urls = "\n".join(
        f"  <url><loc>{base}{path}</loc>"
        + (f"<lastmod>{lastmod}</lastmod>" if lastmod else "")
        + f"<changefreq>{freq}</changefreq><priority>{priority}</priority></url>"
        for path, lastmod, freq, priority in sitemap_entries()
    )
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{urls}\n"
        "</urlset>\n"
    )
    return Response(
        content=body,
        media_type="application/xml; charset=utf-8",
        # 免费实例冷启动可能让 Googlebot 超时；允许边缘缓存，冷启动期间也能返回
        headers={"Cache-Control": "public, max-age=600, s-maxage=3600"},
    )


LANDING_DIR = WEB_DIR / "landing"
ADSENSE_CLIENT = "ca-pub-5427045772881306"


def _landing_page(filename: str) -> HTMLResponse:
    page = LANDING_DIR / filename
    if not page.exists():
        raise HTTPException(status_code=404, detail="页面不存在")
    return HTMLResponse(_with_analytics(page.read_text(encoding="utf-8")))


def _adsense_snippet() -> str:
    """AdSense 加载脚本 + 账户元标记，统一放进 <head>。"""
    return (
        '<meta name="google-adsense-account" content="' + ADSENSE_CLIENT + '">'
        '<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js'
        f'?client={ADSENSE_CLIENT}" crossorigin="anonymous"></script>'
    )


def _with_analytics(html: str) -> str:
    """把 AdSense 与 Google tag 注入 </head>；GTM/GA4 未配置时只注入 AdSense。"""
    from .config import settings

    if "</head>" not in html:
        return html

    gtm = settings.gtm_id.strip()
    ga4 = settings.ga4_id.strip()

    tags = [_adsense_snippet()]
    if gtm:
        tags.append(
            f'<script async src="https://www.googletagmanager.com/gtm.js?id={gtm}"></script>'
        )
    if ga4:
        tags.append(
            f'<script async src="https://www.googletagmanager.com/gtag/js?id={ga4}"></script>'
        )
    if gtm or ga4:
        js = (
            "window.dataLayer=window.dataLayer||[];"
            "function gtag(){dataLayer.push(arguments);}"
            "gtag('js',new Date());"
        )
        if ga4:
            # GTM 已在统计页面浏览时，GA4 直连只发事件，避免重复计数
            spv = "false" if gtm else "true"
            js += f"gtag('config','{ga4}',{{send_page_view:{spv}}});"
        tags.append(f"<script>{js}</script>")
    return html.replace("</head>", "".join(tags) + "</head>", 1)


@app.get("/sitemap.xml/BingSiteAuth.xml", include_in_schema=False)
def bing_site_auth_alias():
    """兼容：Bing 若把 sitemap.xml 当成站点根，会来这个路径取验证文件。"""
    return bing_site_auth()


@app.get("/google216aa9a55ab4e973.html", include_in_schema=False)
def google_site_verification():
    """Google Search Console 站点验证文件（请勿删除）。"""
    f = WEB_DIR / "google216aa9a55ab4e973.html"
    if not f.exists():
        raise HTTPException(status_code=404, detail="验证文件不存在")
    return FileResponse(f, media_type="text/html; charset=utf-8")


@app.get("/BingSiteAuth.xml", include_in_schema=False)
def bing_site_auth():
    """Bing 站长平台站点验证文件。"""
    f = WEB_DIR / "BingSiteAuth.xml"
    if not f.exists():
        raise HTTPException(status_code=404, detail="验证文件不存在")
    return FileResponse(f, media_type="application/xml; charset=utf-8")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>"
        "<rect width='32' height='32' rx='7' fill='#0F5132'/>"
        "<path d='M9 22V10h10M9 16h7' stroke='#fff' stroke-width='2.4' "
        "fill='none' stroke-linecap='round'/></svg>"
    )
    return Response(content=svg, media_type="image/svg+xml")


@app.get("/privacy", include_in_schema=False)
def privacy_page():
    """隐私政策与 Cookie 声明：AdSense 政策要求可公开访问。"""
    return _landing_page("privacy.html")


@app.get("/tools/collection-template", include_in_schema=False)
def landing_collection_template():
    """落地页：非上市企业 ESG 数据采集表模板下载。"""
    return _landing_page("collection-template.html")


@app.get("/tools/carbon-guide", include_in_schema=False)
def landing_carbon_guide():
    """落地页：企业碳核算指南（范围一/二/三）。"""
    return _landing_page("carbon-guide.html")


def _collect_aggregate(
    ticker: str,
    company_name: str,
    stock_code: str,
    year: int,
    from_date: str,
    to_date: str,
    errors: Optional[list[str]] = None,
) -> ESGAggregate:
    """共享的多源采集逻辑（供 /collect 与 /report 复用，消除重复代码）。

    单源失败不阻塞其他源：Yahoo 限流 / NZDPU 无 token / SBTi 接口异常时
    对应字段返回 None。传入 errors 列表时，会把每个数据源的失败原因追加进去，
    便于在获客诊断接口里向前端暴露「哪个源不可达」。
    """
    def _fail(source: str, exc: Exception) -> None:
        logging.warning("%s 采集失败: %s", source, exc)
        if errors is not None:
            errors.append(f"{source}: {type(exc).__name__}: {exc}")

    # HKEX 接口 toDate 超过今天会返回 result=None
    try:
        to_dt = date.fromisoformat(to_date)
        if to_dt > date.today():
            to_date = date.today().isoformat()
    except ValueError:
        pass

    # 7 个数据源互不依赖，并行拉取；云端串行约 50 秒，并行后接近最慢单源耗时
    from concurrent.futures import ThreadPoolExecutor

    def _safe(label: str, fn, default):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            _fail(label, e)
            return default

    with ThreadPoolExecutor(max_workers=8) as pool:
        f_company = pool.submit(
            _safe, "Yahoo", lambda: yfinance_collector.fetch_company_info(ticker), None
        )
        f_yahoo = pool.submit(
            _safe, "Yahoo ESG", lambda: yfinance_collector.fetch_esg_scores(ticker, year), None
        )
        f_nzdpu = pool.submit(
            _safe, "NZDPU", lambda: nzdpu_collector.fetch_emissions(company_name, year), None
        )
        f_hkex = pool.submit(
            _safe,
            "HKEX",
            lambda: hkex_collector.search_esg_reports(stock_code, from_date, to_date),
            [],
        )
        f_hkgov = pool.submit(
            _safe, "HK Gov", lambda: hkgov_collector.fetch_ghg_emissions(year), None
        )
        f_sbti = pool.submit(
            _safe, "SBTi", lambda: sbti_collector.fetch_target(company_name, year), None
        )
        f_sina = pool.submit(
            _safe, "Sina ESG", lambda: sina_esg_collector.fetch_ratings(stock_code, company_name), None
        )
        f_worldbank = pool.submit(
            _safe,
            "World Bank",
            lambda: worldbank_collector.fetch_country_emissions("China", year),
            None,
        )

        company = f_company.result()
        yahoo_esg = f_yahoo.result()
        nzdpu_emis = f_nzdpu.result()
        hkex_reports = f_hkex.result() or []
        hk_benchmark = f_hkgov.result()
        sbti_target = f_sbti.result()
        sina_esg = f_sina.result()
        country_emission = f_worldbank.result()

    if company is not None:
        company.hkex_code = stock_code
    else:
        company = CompanyInfo(ticker=ticker, name=company_name, hkex_code=stock_code)

    return ESGAggregate(
        company=company,
        yahoo_esg=yahoo_esg,
        nzdpu_emissions=nzdpu_emis,
        hkex_reports=hkex_reports,
        hk_benchmark=hk_benchmark,
        sbti_target=sbti_target,
        sina_esg=sina_esg,
        country_emission=country_emission,
    )


_AGG_TTL = 600.0
_agg_cache: dict[str, tuple[float, ESGAggregate]] = {}


def _aggregate_cached(
    ticker: str,
    company_name: str,
    stock_code: str,
    year: int,
    from_date: str,
    to_date: str,
    errors: Optional[list[str]] = None,
) -> ESGAggregate:
    """短期内存缓存：诊断与报告试读会连续请求同一家公司，避免重复拉 7 个数据源。"""
    import time

    key = f"{ticker}|{stock_code}|{year}"
    hit = _agg_cache.get(key)
    if hit and time.time() - hit[0] < _AGG_TTL:
        return hit[1]
    agg = _collect_aggregate(
        ticker, company_name, stock_code, year, from_date, to_date, errors
    )
    _agg_cache[key] = (time.time(), agg)
    return agg


@app.get("/health")
def health():
    return {"status": "ok"}


def _section_payload(markdown: str, free_count: int) -> tuple[list[dict], list[str]]:
    """把报告 Markdown 拆成章节，前 free_count 个实质章节放正文，其余只留标题。"""
    from .reporter import split_markdown_sections

    parts = split_markdown_sections(markdown)
    free: list[dict] = []
    locked: list[str] = []
    used = 0
    for part in parts:
        head, _, body = part.partition("\n")
        title = head.lstrip("#").strip()
        if not head.startswith("## "):
            # 一级标题与元信息属于封面，免费可见，不占免费配额
            free.append({"title": title, "markdown": part, "body": body.strip()})
            continue
        if used < free_count:
            free.append({"title": title, "markdown": part, "body": body.strip()})
            used += 1
        else:
            locked.append(title)
    return free, locked

# ----- Yahoo Finance -----
@app.get("/yahoo/company/{ticker}", response_model=CompanyInfo, tags=["yfinance"])
def get_company_info(ticker: str):
    """获取公司基本信息（行业、板块等）。"""
    try:
        return yfinance_collector.fetch_company_info(ticker)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"yfinance error: {e}")


@app.get("/yahoo/esg/{ticker}", response_model=ESGScore, tags=["yfinance"])
def get_yahoo_esg(ticker: str, year: int = Query(default=date.today().year)):
    """获取 Yahoo/Sustainalytics ESG 评分。"""
    try:
        return yfinance_collector.fetch_esg_scores(ticker, year)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"yfinance error: {e}")


# ----- NZDPU -----
@app.get("/nzdpu/emissions", response_model=EmissionRecord, tags=["nzdpu"])
def get_nzdpu_emissions(
    company_name: str,
    year: int = Query(default=date.today().year),
):
    """获取 NZDPU 公司级温室气体排放。"""
    return nzdpu_collector.fetch_emissions(company_name, year)


# ----- HKEX ESG Reports -----
@app.get("/hkex/reports", response_model=list[HKEXReportMeta], tags=["hkex"])
def search_hkex_reports(
    stock_code: str = Query(..., description="港交所代码，如 09988"),
    from_date: str = Query(..., description="YYYY-MM-DD"),
    to_date: str = Query(..., description="YYYY-MM-DD"),
):
    """搜索港交所披露的 ESG 报告元数据。"""
    return hkex_collector.search_esg_reports(stock_code, from_date, to_date)


@app.post("/hkex/reports/download", response_model=HKEXReportMeta, tags=["hkex"])
def download_hkex_report(meta: HKEXReportMeta):
    """下载 HKEX ESG PDF 到本地缓存目录。"""
    try:
        hkex_collector.download_report(meta)
        return meta
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"download error: {e}")


# ----- HK Government Open Data -----
@app.get("/hkgov/ghg", response_model=Optional[HKGovIndicator], tags=["hkgov"])
def get_hk_ghg_emissions(year: int = Query(default=date.today().year)):
    """获取香港温室气体排放数据集（行业基准因子）。"""
    return hkgov_collector.fetch_ghg_emissions(year)


# ----- SBTi（科学碳目标）-----
@app.get("/sbti/target", response_model=SBTiTarget, tags=["sbti"])
def get_sbti_target(
    company_name: str = Query(..., description="公司英文全称"),
    year: int = Query(default=date.today().year),
):
    """查询公司是否设定科学碳目标（SBTi）。免费数据，无需 token。"""
    return sbti_collector.fetch_target(company_name, year)


# ----- 新浪财经 ESG 评级（多机构）-----
@app.get("/sina-esg/ratings", response_model=MultiAgencyESG, tags=["sina_esg"])
def get_sina_esg_ratings(
    stock_code: str = Query(..., description="港交所代码如 09988，或新浪格式如 hk09988/sh600519"),
    company_name: str = Query("", description="公司名称（可选，仅用于记录）"),
):
    """查询多机构 ESG 评级（MSCI/标普/中证指数/国证/商道融绿等）。免费无 token。"""
    return sina_esg_collector.fetch_ratings(stock_code, company_name)


# ----- World Bank（国家级排放基准）-----
@app.get("/worldbank/emissions", response_model=Optional[CountryEmission], tags=["worldbank"])
def get_worldbank_emissions(
    country: str = Query("China", description="国家名（英文），如 China / Hong Kong / USA"),
    year: Optional[int] = Query(None, description="目标年份，不传取最新"),
):
    """获取国家级温室气体排放基准（World Bank Open Data，免费无 token）。"""
    return worldbank_collector.fetch_country_emissions(country, year)


# ----- 综合采集 -----
@app.get("/collect/esg/{ticker}", response_model=ESGAggregate, tags=["aggregate"])
def collect_esg(
    ticker: str,
    company_name: str = Query(..., description="公司全称，用于 NZDPU/SBTi/CDP 查询"),
    stock_code: str = Query(..., description="港交所代码，如 09988"),
    year: int = Query(default=date.today().year),
    from_date: str = Query(default=None, description="YYYY-MM-DD，默认当年 1-1"),
    to_date: str = Query(default=None, description="YYYY-MM-DD，默认今日"),
):
    """一次性采集多源 ESG 数据，返回合并视图，供下游报告生成层使用。

    包含：Yahoo ESG / NZDPU 排放 / HKEX 报告 / HK 行业基准 /
    SBTi 目标 / CDP 评分 / ClimateWatch 国家排放基准。
    单源失败不阻塞其他源。
    """
    if not from_date:
        from_date = f"{year}-01-01"
    if not to_date:
        to_date = min(date(year, 12, 31), date.today()).isoformat()
    return _collect_aggregate(ticker, company_name, stock_code, year, from_date, to_date)


# ----- LLM 抽取 -----
@app.post("/extract", response_model=ESGKPIs, tags=["extract"])
def extract_kpis(
    pdf_path: str = Query(..., description="本地 PDF 路径，如 data/hkex_reports/00005_2024-03-22.pdf"),
    company_name: str = Query(..., description="公司名称"),
    stock_code: str = Query(..., description="港交所代码，如 00005"),
    report_year: int = Query(..., description="报告年份"),
    save: bool = Query(True, description="是否落盘到 data/cache/kpis/"),
):
    """从已下载的 HKEX ESG PDF 中抽取结构化 KPI。

    需要在 .env 配置 LLM_API_KEY / LLM_API_BASE / LLM_MODEL。
    支持 OpenAI / DeepSeek / Ollama / vLLM 等任意 OpenAI 兼容协议。
    """
    try:
        kpis = extract_kpis_from_pdf(
            pdf_path=pdf_path,
            company_name=company_name,
            stock_code=stock_code,
            report_year=report_year,
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))
    if save:
        save_kpis(kpis)
    return kpis


# ----- 报告生成 -----
@app.post("/report", response_model=ESGReport, tags=["report"])
def build_report(
    ticker: str = Query(..., description="Yahoo ticker，如 0005.HK"),
    company_name: str = Query(..., description="公司全称，用于 NZDPU 和报告标题"),
    stock_code: str = Query(..., description="港交所代码，如 00005"),
    year: int = Query(..., description="报告年份"),
    pdf_path: str = Query(..., description="HKEX ESG PDF 路径，用于 LLM 抽取"),
    use_llm_narrative: bool = Query(True, description="是否调 LLM 生成叙述章节"),
    save: bool = Query(True, description="是否落盘到 data/cache/reports/"),
):
    """端到端：collect (多源采集) + extract (LLM 抽取) + reporter (生成 Markdown)。

    流程：
    1. 调 _collect_aggregate 拿 ESGAggregate（含 Yahoo/NZDPU/HKEX/HKGov/SBTi/CDP/ClimateWatch）
    2. 调 extract_kpis_from_pdf 拿 ESGKPIs
    3. 调 generate_report 合并生成 ESGReport
    """
    from datetime import date as _date
    from_date = f"{year}-01-01"
    to_date = min(_date(year, 12, 31), _date.today()).isoformat()

    # 复用共享采集逻辑（消除与 /collect 端点的重复代码）
    aggregate = _collect_aggregate(
        ticker, company_name, stock_code, year, from_date, to_date
    )

    try:
        kpis = extract_kpis_from_pdf(
            pdf_path=pdf_path,
            company_name=company_name,
            stock_code=stock_code,
            report_year=year,
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))

    report = generate_report(
        aggregate=aggregate,
        kpis=kpis,
        use_llm_narrative=use_llm_narrative,
    )
    if save:
        save_report(report)
    return report


# ----- Peer-based 报告（非上市公司）-----
@app.get("/peers/industries", tags=["peers"])
def list_industries():
    """列出所有支持的行业（用于 peer-based 报告选行业）。"""
    from .industry_peers import PEER_LIBRARY, INDUSTRY_ALIASES
    return {
        "industries": list(PEER_LIBRARY.keys()),
        "aliases": list(INDUSTRY_ALIASES.keys()),
    }


@app.get("/peers/{industry}", tags=["peers"])
def list_peers(industry: str):
    """列出某行业的标杆公司。"""
    from .industry_peers import get_peers, resolve_industry
    std = resolve_industry(industry)
    if not std:
        raise HTTPException(status_code=404, detail=f"不支持的行业: {industry}")
    peers = get_peers(std)
    return [p.__dict__ for p in peers]


@app.post("/report/peer", response_model=ESGReport, tags=["report"])
def build_peer_report(
    company_name: str = Query(..., description="目标非上市公司名称"),
    industry: str = Query(..., description="行业，支持中文：银行/保险/地产/科技/公用事业/能源/零售/物流/医疗"),
    year: int = Query(..., description="报告年份"),
    peer_index: int = Query(0, description="标杆公司索引（默认 0，即行业列表第一个）"),
    peer_kpis_path: Optional[str] = Query(None, description="已抽取的标杆 KPI JSON 路径；若不传，自动从标杆 HKEX 报告抽取"),
    self_kpis_path: Optional[str] = Query(None, description="目标公司自报 KPI JSON 路径（可选）"),
    use_llm_narrative: bool = Query(True, description="是否调 LLM 生成叙述章节"),
    save: bool = Query(True, description="是否落盘到 data/cache/reports/"),
):
    """为非上市公司基于行业标杆生成 ESG 报告。

    流程：
    1. 行业 → 标杆公司（industry_peers）
    2. 取标杆 ESGKPIs：若 peer_kpis_path 已提供则直接读取，否则搜索并下载标杆最新 HKEX ESG PDF → LLM 抽取
    3. 调 generate_peer_report 生成报告
    """
    import json
    from pathlib import Path
    from .extractor import extract_kpis_from_pdf, save_kpis
    from .industry_peers import get_peers, resolve_industry
    from .reporter import generate_peer_report, save_report

    std = resolve_industry(industry)
    if not std:
        raise HTTPException(
            status_code=404,
            detail=f"不支持的行业: {industry}，调用 /peers/industries 查看支持的行业"
        )
    peers = get_peers(std)
    if peer_index >= len(peers):
        raise HTTPException(
            status_code=400,
            detail=f"peer_index {peer_index} 超出范围（行业 {std} 只有 {len(peers)} 个标杆）"
        )
    peer = peers[peer_index]

    # 获取标杆 ESGKPIs
    if peer_kpis_path:
        kpi_file = Path(peer_kpis_path)
        if not kpi_file.exists():
            raise HTTPException(status_code=404, detail=f"KPI 文件不存在: {peer_kpis_path}")
        peer_kpis = ESGKPIs.model_validate_json(kpi_file.read_text(encoding="utf-8"))
    else:
        # 自动搜索并抽取标杆最新 ESG 报告
        from datetime import date as _date
        from_date = f"{year - 1}-01-01"  # 取上一年报告（X 财年报告在 X+1 年发布）
        to_date = min(_date(year, 12, 31), _date.today()).isoformat()
        reports = hkex_collector.search_esg_reports(peer.stock_code, from_date, to_date)
        if not reports:
            raise HTTPException(
                status_code=404,
                detail=f"未找到标杆 {peer.name}（{peer.stock_code}）在 {year} 年附近的 HKEX ESG 报告"
            )
        # 选最新一份
        latest = max(reports, key=lambda r: r.release_date)
        downloaded = hkex_collector.download_report(latest)
        try:
            peer_kpis = extract_kpis_from_pdf(
                pdf_path=downloaded,
                company_name=peer.name,
                stock_code=peer.stock_code,
                report_year=year,
            )
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"标杆 KPI 抽取失败: {e}")

    # 目标公司自报 KPI（可选）
    self_kpis = None
    if self_kpis_path:
        f = Path(self_kpis_path)
        if f.exists():
            self_kpis = ESGKPIs.model_validate_json(f.read_text(encoding="utf-8"))

    # 香港行业基准
    hk_benchmark = hkgov_collector.fetch_ghg_emissions(year)

    report = generate_peer_report(
        company_name=company_name,
        industry=industry,
        report_year=year,
        peer_kpis=peer_kpis,
        peer_company_name=peer.name,
        peer_stock_code=peer.stock_code,
        peer_notes=peer.notes,
        self_kpis=self_kpis,
        hk_benchmark=hk_benchmark,
        use_llm_narrative=use_llm_narrative,
    )
    if save:
        save_report(report)
    return report


# ----- 非上市企业：客户填报数据 → 对标 → 定制报告 -----
@app.post("/client/analyze", response_model=ClientAnalysis, tags=["client"])
def analyze_client_data(
    excel_path: str = Query(..., description="客户填报的采集表路径（xlsx）"),
    industry: Optional[str] = Query(None, description="覆盖表中的行业，如 制造业/电子科技/金融"),
):
    """解析客户采集表并做行业对标，返回结构化差距分析。"""
    from .benchmark import analyze, normalize_industry
    from .client_data import derive_metrics, load_client_excel

    try:
        client = load_client_excel(excel_path)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    key = normalize_industry(industry or client.profile.industry)
    return analyze(client, key, derive_metrics(client))


@app.post("/client/report", response_model=ESGReport, tags=["client"])
def build_client_report_endpoint(
    excel_path: str = Query(..., description="客户填报的采集表路径（xlsx）"),
    industry: Optional[str] = Query(None, description="覆盖表中的行业"),
    use_llm_narrative: bool = Query(
        True, description="是否调用 LLM 生成第3、7章叙述；失败自动回落为确定性文本"
    ),
    target_rating: Optional[str] = Query(
        None, description="目标评级（A/AA）；填写后在报告中新增评级提升路径章节"
    ),
    materiality_json: str = Query("", description="双重重要性评估 JSON，提供后第三章改为评估结果"),
    save: bool = Query(True, description="是否落盘到 data/cache/reports/"),
):
    """基于客户填报数据生成定制化 ESG 报告。

    数据与对标为确定性计算；use_llm_narrative=True 时额外生成两段叙述文字，
    LLM 不可用或输出异常时自动降级，不影响报告产出。
    """
    from .benchmark import analyze, normalize_industry
    from .client_data import derive_metrics, load_client_excel
    from .client_report import build_client_report, save_client_report

    try:
        client = load_client_excel(excel_path)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    key = normalize_industry(industry or client.profile.industry)
    analysis = analyze(client, key, derive_metrics(client))
    report = build_client_report(
        analysis, use_llm_narrative=use_llm_narrative, target_rating=target_rating,
        materiality=_parse_materiality(materiality_json),
    )
    if save:
        save_client_report(report, analysis)
    return report


@app.get("/client/template-lite", tags=["client"])
def download_client_template_lite(
    request: Request,
    code: str = Query("", description="精简版采集表授权码（管理员口令亦可）"),
):
    """下载精简版采集表（20 项核心指标）：需「精简采集表」授权码。

    精简版只含 E 9 / S 6 / G 5 共 20 项，结构与完整版一致，可直接上传诊断。
    完整采集表授权码同样可下载精简版（完整版包含全部字段），反之不行。
    """
    if _license_plan(code) not in ("admin", "template", "template_lite"):
        if "text/html" in (request.headers.get("accept") or ""):
            return RedirectResponse("/tools/collection-template?unlock=1#unlock", status_code=303)
        raise HTTPException(
            status_code=402,
            detail={
                "code": "TEMPLATE_LITE_LOCKED",
                "message": "精简版采集表需「精简采集表」授权码，指标清单仍可免费查看。",
                "unlock_url": "/tools/collection-template?unlock=1#unlock",
            },
        )
    tpl = Path(__file__).resolve().parent.parent / "docs" / "非上市企业ESG数据采集表-精简版.xlsx"
    if not tpl.exists():
        raise HTTPException(status_code=404, detail="精简版模板文件不存在")
    return FileResponse(
        tpl,
        filename="esg_collection_template_lite.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.get("/client/template", tags=["client"])
def download_client_template(
    request: Request,
    code: str = Query("", description="付费授权码（管理员口令亦可）"),
):
    """下载空白数据采集表模板（付费）：需授权码，未授权跳转到获取页。"""
    if _license_plan(code) not in ("admin", "template"):
        if "text/html" in (request.headers.get("accept") or ""):
            return RedirectResponse("/tools/collection-template?unlock=1#unlock", status_code=303)
        raise HTTPException(
            status_code=402,
            detail={
                "code": "TEMPLATE_LOCKED",
                "message": "采集表模板需「完整采集表」授权码，报告码与润色版码不可通用。",
                "unlock_url": "/tools/collection-template?unlock=1#unlock",
            },
        )
    tpl = Path(__file__).resolve().parent.parent / "docs" / "非上市企业ESG数据采集表.xlsx"
    if not tpl.exists():
        raise HTTPException(status_code=404, detail="模板文件不存在")
    return FileResponse(
        tpl,
        filename="esg_collection_template.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


MAX_UPLOAD_BYTES = 10 * 1024 * 1024


@app.post("/client/report/upload", response_model=ESGReport, tags=["client"])
async def build_client_report_upload(
    file: UploadFile = File(..., description="填写完成的采集表（.xlsx）"),
    industry: Optional[str] = Form(None, description="覆盖表中的行业"),
    target_rating: Optional[str] = Form(None, description="目标评级（A/AA）"),
    materiality_json: str = Form("", description="双重重要性评估 JSON，提供后第三章改为评估结果"),
    use_llm_narrative: bool = Form(True),
    save: bool = Form(True),
    code: str = Query("", description="完整诊断报告授权码（或管理员口令）"),
):
    """上传采集表 → 生成完整报告（需「完整诊断报告」授权）。"""
    import uuid

    from .benchmark import analyze, normalize_industry
    from .client_data import derive_metrics, load_client_excel
    from .client_report import build_client_report, save_client_report

    if _license_plan(code) not in ("admin", "report"):
        raise HTTPException(
            status_code=402,
            detail={
                "code": "REPORT_LOCKED",
                "message": "完整报告需「完整诊断报告」授权码；采集表码与润色版码不可通用。",
                "unlock_url": "/#pricing",
            },
        )

    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".xlsx", ".xlsm"):
        raise HTTPException(status_code=400, detail="仅支持 .xlsx / .xlsm 格式的采集表")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="上传文件为空")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="文件超过 10MB 限制")

    upload_dir = settings.cache_dir / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    target = upload_dir / f"{uuid.uuid4().hex}{suffix}"
    target.write_bytes(content)

    try:
        client = load_client_excel(target)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    key = normalize_industry(industry or client.profile.industry)
    analysis = analyze(client, key, derive_metrics(client))
    report = build_client_report(
        analysis, use_llm_narrative=use_llm_narrative, target_rating=target_rating,
        materiality=_parse_materiality(materiality_json),
    )
    if save:
        save_client_report(report, analysis)
    return report


# ========================================================
# 获客漏斗：留资 + 快速诊断（不跑完整报告、不调 LLM）
# 原有端点保持不动，获客版 UI 调下面三个端点
# ========================================================

import json as _json  # noqa: E402
from datetime import datetime  # noqa: E402


@app.post("/api/leads", tags=["leads"])
async def save_lead(
    company: str = Form(..., description="公司全称"),
    contact: str = Form("", description="联系人姓名"),
    email: str = Form("", description="邮箱（或电话/微信）"),
    stock_code: str = Form("", description="港交所代码（上市公司填，如 00700；非上市留空）"),
    industry: str = Form("", description="所属行业"),
    source: str = Form("web", description="来源渠道"),
    note: str = Form("", description="备注或问题"),
    utm_source: str = Form("", description="广告或渠道来源"),
    utm_medium: str = Form("", description="渠道类型"),
    utm_campaign: str = Form("", description="活动名称"),
):
    """保存留资信息到 /tmp/esg/leads/（云环境唯一可写目录）。

    每条记录一个 JSON 文件；定期导出就是潜在客户列表。
    Render 重启后自动清理，适合轻量获客场景。
    """
    from .config import settings

    lead = {
        "company": company.strip(),
        "contact": contact.strip(),
        "email": email.strip(),
        "stock_code": stock_code.strip(),
        "industry": industry.strip(),
        "source": source.strip(),
        "note": note.strip(),
        "utm": {
            "source": utm_source.strip(),
            "medium": utm_medium.strip(),
            "campaign": utm_campaign.strip(),
        },
        "created_at": datetime.utcnow().isoformat() + "Z",
    }
    fname = f"lead_{datetime.utcnow().strftime('%Y%m%d_%H%M%S_%f')[:-3]}.json"
    (settings.lead_dir / fname).write_text(
        _json.dumps(lead, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logging.info("Lead saved: %s (%s)", company, email)

    # webhook 转发：/tmp 会在重新部署时清空，转发到飞书/钉钉/n8n 才是线索不丢的可靠方式
    if settings.lead_webhook_url:
        _notify_lead_webhook(settings.lead_webhook_url, lead)

    # 自动回信 + 负责人通知（未配置 SMTP 时跳过）
    if settings.smtp_user and settings.smtp_pass:
        _send_lead_flow(lead)

    return {"status": "ok", "message": "留资成功，24 小时内会有专人联系"}


def _send_lead_flow(lead: dict) -> None:
    """后台线程发信，不阻塞用户提交。"""
    import threading

    threading.Thread(target=_send_lead_emails, args=(lead,), daemon=True).start()


def _send_lead_emails(lead: dict) -> None:
    from .config import settings

    base = "https://esg-v1-0uyh.onrender.com"
    to = (lead.get("email") or "").strip()

    if "@" in to:
        html = f"""<div style="font-family:-apple-system,'Microsoft YaHei',sans-serif;font-size:14px;line-height:1.8;color:#161A17">
<p>你好，{lead.get('contact') or lead.get('company')}：</p>
<p>已收到你的信息。这是你需要的资料：</p>
<ul>
  <li><a href="{base}/tools/collection-template">非上市企业 ESG 数据采集表（付费获取，指标清单可免费查看）</a></li>
  <li><a href="{base}/tools/carbon-guide">碳核算指南：范围一/二/三怎么算</a></li>
  <li><a href="{base}/">在线试用：上传采集表自动诊断并出报告</a></li>
</ul>
<p>采集表模板已改为付费下载。如果你在这次调整前已下载过旧版，或已填好的表需要继续使用，
直接回复本邮件即可获取过渡授权码，不影响已填数据的诊断。</p>
<p>如果需要我帮你判断贵司该从哪里开始，直接回复这封邮件，或加 WhatsApp
<a href="https://wa.me/85270135587">+852 7013 5587</a>。</p>
<p style="color:#6B726C;font-size:12px">ESG 智能报告系统 · 本邮件由系统自动发送</p>
</div>"""
        _send_mail(to, "你的 ESG 资料与碳核算指南", html)

    if settings.notify_email:
        utm = lead.get("utm") or {}
        html = f"""<div style="font-family:-apple-system,'Microsoft YaHei',sans-serif;font-size:14px;line-height:1.8">
<h3 style="margin:0 0 8px">新留资</h3>
<p>公司：{lead.get('company')}<br>
联系人：{lead.get('contact') or '—'}<br>
邮箱：{lead.get('email') or '—'}<br>
行业：{lead.get('industry') or '—'}<br>
港股代码：{lead.get('stock_code') or '—'}<br>
来源：{lead.get('source')}<br>
渠道：{utm.get('source') or '—'} / {utm.get('medium') or '—'} / {utm.get('campaign') or '—'}<br>
备注：{lead.get('note') or '—'}<br>
时间：{lead.get('created_at')}</p>
</div>"""
        _send_mail(settings.notify_email, f"新留资：{lead.get('company')}", html)


def _send_mail(to: str, subject: str, html: str) -> None:
    """SMTP 发信。失败只记日志，不影响留资主流程。"""
    import smtplib
    import ssl
    from email.message import EmailMessage

    from .config import settings

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from or settings.smtp_user
    msg["To"] = to
    msg.set_content("请使用支持 HTML 的邮件客户端查看。")
    msg.add_alternative(html, subtype="html")
    try:
        if settings.smtp_port == 465:
            with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=20) as s:
                s.login(settings.smtp_user, settings.smtp_pass)
                s.send_message(msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as s:
                s.starttls(context=ssl.create_default_context())
                s.login(settings.smtp_user, settings.smtp_pass)
                s.send_message(msg)
        logging.info("Mail sent: %s", to)
    except Exception as e:  # noqa: BLE001
        logging.warning("Mail failed %s: %s", to, e)


def _notify_lead_webhook(url: str, lead: dict) -> None:
    """把留资 goroutine 之外地推到 webhook。失败只记日志，不影响用户提交。"""
    text = (
        "【ESG 新留资】\n"
        f"公司：{lead['company']}\n"
        f"联系人：{lead['contact'] or '—'}\n"
        f"联系方式：{lead['email']}\n"
        f"港股代码：{lead['stock_code'] or '—'}\n"
        f"行业：{lead['industry'] or '—'}\n"
        f"来源：{lead['source']}\n"
        f"渠道：{(lead.get('utm') or {}).get('source') or '—'} / "
        f"{(lead.get('utm') or {}).get('medium') or '—'} / "
        f"{(lead.get('utm') or {}).get('campaign') or '—'}\n"
        f"备注：{lead['note'] or '—'}\n"
        f"时间：{lead['created_at']}"
    )
    try:
        import httpx as _httpx

        with _httpx.Client(timeout=8.0, follow_redirects=True) as c:
            # 飞书/钉钉/企业微信机器人普遍接受 {"text": ...}；其他端可按需改成原始 JSON
            c.post(url, json={"text": text, "msgtype": "text", "lead": lead})
    except Exception as e:  # noqa: BLE001
        logging.warning("留资 webhook 推送失败: %s", e)


def _require_admin(token: str) -> None:
    """校验管理口令；未配置 ADMIN_TOKEN 时整体禁用。"""
    if not settings.admin_token:
        raise HTTPException(status_code=403, detail="未配置 ADMIN_TOKEN，管理页已禁用")
    if token != settings.admin_token:
        raise HTTPException(status_code=403, detail="口令错误")


def _is_admin(token: str) -> bool:
    """口令正确时返回 True，用于给管理员解锁完整报告（不抛异常）。"""
    return bool(settings.admin_token) and token == settings.admin_token


def _license_plan(code: str) -> str:
    """返回授权等级：admin（万能钥匙）/ template（已购采集表）/ ''（无效）。"""
    if _is_admin(code):
        return "admin"
    return verify_template_license(code)


@app.get("/api/entitle/check", tags=["entitle"])
def entitle_check(code: str = "", scope: str = "export"):
    """校验授权码与作用域。

    template / template_lite / report（export 同义）/ polish 各自独立，各码只能解锁自己的商品；
    完整采集表码额外可解锁精简版；any 接受任一有效码；管理员口令始终直通。
    默认 export 供报告导出使用。
    """
    plan = _license_plan(code)
    scope = (scope or "export").strip().lower()
    if scope == "export":
        scope = "report"
    if scope == "any":
        entitled = bool(plan)
    elif scope == "template_lite":
        # 完整采集表包含精简版全部字段，已购完整版无需再买精简版
        entitled = plan in ("template_lite", "template", "admin")
    else:
        entitled = plan in (scope, "admin")
    return {"entitled": entitled, "plan": plan}


def _parse_materiality(raw: str) -> dict | None:
    """解析前端传来的双重重要性评估 JSON；空串或解析失败都按未提供处理。"""
    if not raw or not raw.strip():
        return None
    import json

    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="materiality_json 不是合法 JSON")
    return data if isinstance(data, dict) else None


@app.get("/api/materiality/topics", tags=["materiality"])
def materiality_topics(industry: str = Query("unknown", description="行业键")):
    """返回某行业的双重重要性议题池与建议初值。"""
    from . import materiality

    return materiality.topics(industry)


@app.post("/api/materiality/assess", tags=["materiality"])
def materiality_assess(payload: dict):
    """按企业自评分数计算双轴矩阵，返回结果与可插入报告的 Markdown。"""
    from . import materiality

    result = materiality.assess(payload)
    return {**result, "markdown": materiality.to_markdown(result)}


@app.post("/api/materiality/suggest", tags=["materiality"])
async def materiality_suggest(
    file: UploadFile = File(..., description="已填写的采集表（.xlsx / .xlsm）"),
    industry: str = Form("", description="可选；不传则按采集表内行业"),
):
    """根据采集数据与行业对标，为每个议题生成可解释的评分建议（仅供参考，企业可覆盖）。"""
    import uuid

    from . import materiality as mat
    from .benchmark import analyze, normalize_industry
    from .client_data import derive_metrics, load_client_excel

    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".xlsx", ".xlsm"):
        raise HTTPException(status_code=400, detail="仅支持 .xlsx / .xlsm 格式")
    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="文件超过 10MB")

    from .config import settings

    upload_dir = settings.cache_dir / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    target = upload_dir / f"{uuid.uuid4().hex}{suffix}"
    target.write_bytes(content)
    try:
        client = load_client_excel(target)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    key = normalize_industry(industry or client.profile.industry or "")
    analysis = analyze(client, key, derive_metrics(client))
    return mat.suggest_from_analysis(analysis)


@app.get("/admin/leads", tags=["leads"])
def admin_leads(token: str = Query("", description="管理口令（ADMIN_TOKEN）")):
    """查看已收集的留资线索（HTML 表格）。"""
    from .config import settings

    _require_admin(token)

    rows: list[dict] = []
    for f in sorted(settings.lead_dir.glob("lead_*.json"), reverse=True):
        try:
            rows.append(_json.loads(f.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            continue

    def esc(v: object) -> str:
        return (
            str(v if v is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        )

    body = "".join(
        "<tr>"
        f"<td>{esc(r.get('created_at'))}</td>"
        f"<td><b>{esc(r.get('company'))}</b></td>"
        f"<td>{esc(r.get('contact'))}</td>"
        f"<td>{esc(r.get('email'))}</td>"
        f"<td>{esc(r.get('stock_code'))}</td>"
        f"<td>{esc(r.get('industry'))}</td>"
        f"<td>{esc(r.get('source'))}</td>"
        f"<td>{esc(r.get('note'))}</td>"
        "</tr>"
        for r in rows
    ) or "<tr><td colspan='8'>暂无留资</td></tr>"

    html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>留资线索（{len(rows)}）</title>
<style>
body{{font-family:"Microsoft YaHei",sans-serif;margin:24px;color:#161A17;background:#FBFBF7}}
h1{{font-size:18px}}
table{{border-collapse:collapse;width:100%;font-size:12.5px;background:#fff}}
th,td{{border:1px solid #E2E3D8;padding:7px 9px;text-align:left;vertical-align:top}}
th{{background:#F7F7F1;color:#6B726C;font-weight:600}}
.note{{color:#6B726C;font-size:12px;margin-bottom:12px}}
</style></head><body>
<h1>留资线索 · 共 {len(rows)} 条</h1>
<p class="note">数据存于容器 /tmp，重新部署会清空。请配置 LEAD_WEBHOOK_URL 做持久化转发。</p>
<table><thead><tr>
<th>时间</th><th>公司</th><th>联系人</th><th>联系方式</th>
<th>港股代码</th><th>行业</th><th>来源</th><th>备注</th>
</tr></thead><tbody>{body}</tbody></table>
</body></html>"""
    return HTMLResponse(content=html)


_ADMIN_CSS = """
body{font-family:"Microsoft YaHei",sans-serif;margin:0;background:#FBFBF7;color:#161A17}
.wrap{max-width:1100px;margin:0 auto;padding:24px}
h1{font-size:20px;margin:0 0 6px}
.note{color:#6B726C;font-size:12px;margin:0 0 18px}
.card{background:#fff;border:1px solid #E2E3D8;border-radius:10px;padding:18px;margin-bottom:18px}
label{display:block;font-size:12px;color:#6B726C;margin-bottom:5px}
input[type=text],input[type=number]{width:100%;padding:9px 11px;border:1px solid #E2E3D8;
  border-radius:7px;font-size:13px;font-family:inherit}
.row{display:flex;gap:12px;flex-wrap:wrap}
.row>div{flex:1;min-width:160px}
button{background:#0F5132;color:#fff;border:0;border-radius:7px;padding:10px 18px;
  font-size:13px;font-weight:600;cursor:pointer;font-family:inherit}
button:hover{background:#1F6B4C}
.btn2{background:#fff;color:#0F5132;border:1px solid #C9DCD2}
.warn{background:#FAF4F0;border-left:3px solid #A8542A;padding:10px 12px;
  border-radius:7px;font-size:12.5px;color:#6B4432;margin-bottom:16px}
.info{background:#F2F6F4;border-left:3px solid #0F5132;padding:10px 12px;
  border-radius:7px;font-size:12.5px;color:#28453A;margin-bottom:16px}
pre{white-space:pre-wrap;word-break:break-word;background:#fff;border:1px solid #E2E3D8;
  border-radius:10px;padding:20px;font-size:13px;line-height:1.75;
  font-family:"Microsoft YaHei",Consolas,monospace}
a{color:#0F5132}
"""


def _admin_report_form(token: str, message: str = "") -> str:
    import html as _html

    msg = (
        f'<div class="warn">{_html.escape(message)}</div>' if message else ""
    )
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>生成完整报告</title><style>{_ADMIN_CSS}</style></head><body><div class="wrap">
<h1>生成完整 ESG 报告</h1>
<p class="note">输入港股代码即可：自动检索港交所 ESG 报告 → 下载 PDF → 抽取 KPI → 生成八章报告。
首次生成约 1–3 分钟；勾选 LLM 叙述会更慢，且需要配置 LLM_API_KEY。</p>
{msg}
<form class="card" method="get" action="/admin/report">
  <input type="hidden" name="token" value="{_html.escape(token)}">
  <div class="row">
    <div><label>港股代码</label>
      <input type="text" name="stock_code" placeholder="如 06893" required></div>
    <div><label>公司名称（可留空）</label>
      <input type="text" name="company_name" placeholder="如 中国水务"></div>
    <div><label>报告年度</label>
      <input type="number" name="year" placeholder="留空取上一年"></div>
    <div><label>LLM 叙述（1=开，0=关）</label>
      <input type="number" name="llm" value="0" min="0" max="1"></div>
  </div>
  <div style="margin-top:12px"><label>PDF 直链（可选；HKEX 自动检索失败时填写）</label>
    <input type="text" name="pdf_url"
           placeholder="https://www1.hkexnews.hk/listedco/listconews/sehk/2025/xxxx/xxxx.pdf"></div>
  <div style="margin-top:12px;font-size:12.5px;color:#3A403B">
    <label style="display:flex;gap:8px;align-items:center;color:#3A403B">
      <input type="checkbox" name="public_only" value="1" style="width:auto">
      只看公开数据（跳过港交所 PDF 检索与抽取，约 10 秒出报告）
    </label>
  </div>
  <div style="margin-top:16px"><button type="submit">生成报告</button></div>
</form>
<p class="note"><a href="/admin/leads?token={_html.escape(token)}">← 返回留资线索</a></p>
</div></body></html>"""


@app.get("/admin/report", tags=["admin"])
def admin_report(
    token: str = Query("", description="管理口令（ADMIN_TOKEN）"),
    stock_code: str = Query("", description="港股代码，如 06893"),
    company_name: str = Query("", description="公司名称"),
    year: int = Query(0, description="报告年度，0 表示取上一年"),
    llm: int = Query(0, description="1=生成 LLM 叙述"),
    pdf_url: str = Query("", description="可选：直接指定 ESG 报告 PDF 链接"),
    public_only: int = Query(0, description="1=只跑公开数据，跳过 PDF 检索与抽取"),
):
    """管理端：一键生成某只港股的完整 ESG 报告（HTML 预览 + 下载 Markdown）。"""
    import html as _html

    _require_admin(token)

    if not stock_code.strip():
        return HTMLResponse(_admin_report_form(token))

    code = stock_code.strip()
    y = year
    if not y or y < 2000 or y > date.today().year + 1:
        y = date.today().year - 1
    ticker = f"{code.lstrip('0').zfill(5)}.HK"
    name = company_name.strip() or code
    from_date = f"{y - 1}-01-01"
    to_date = min(date(y, 12, 31), date.today()).isoformat()

    steps: list[str] = []
    problems: list[str] = []

    # 1) 检索港交所 ESG 报告（公开数据模式下整段跳过）
    latest = None
    if public_only:
        steps.append("公开数据模式：已跳过 PDF 下载与正文抽取（仅查报告元数据）")
    else:
        try:
            metas = hkex_collector.search_esg_reports(code, from_date, to_date)
        except Exception as e:  # noqa: BLE001
            metas = []
            problems.append(f"HKEX 检索失败：{type(e).__name__}: {e}")
        if metas:
            latest = max(metas, key=lambda m: m.release_date)
            steps.append(
                f"检索到 {len(metas)} 份 ESG 报告，取最新："
                f"{latest.release_date} {latest.report_title}"
            )
        else:
            problems.append("未检索到该公司的 ESG 报告，报告将只包含公开数据部分")

    # 2) 下载 PDF：优先用显式传入的链接，其次用 HKEX 检索结果
    pdf_path = None
    if public_only:
        pass
    elif pdf_url.strip():
        try:
            import httpx as _httpx

            with _httpx.Client(
                headers={"User-Agent": settings.user_agent},
                follow_redirects=True,
                timeout=120.0,
            ) as c:
                resp = c.get(pdf_url.strip())
                resp.raise_for_status()
            pdf_dir = settings.hkex_download_dir
            pdf_dir.mkdir(parents=True, exist_ok=True)
            pdf_path = pdf_dir / f"{code}_{y}_manual.pdf"
            pdf_path.write_bytes(resp.content)
            steps.append(f"已下载指定 PDF（{len(resp.content) // 1024} KB）")
        except Exception as e:  # noqa: BLE001
            problems.append(f"指定 PDF 下载失败：{type(e).__name__}: {e}")
    elif latest is not None:
        try:
            pdf_path = hkex_collector.download_report(latest)
            steps.append(f"PDF 已就绪：{pdf_path.name}")
        except Exception as e:  # noqa: BLE001
            problems.append(f"PDF 下载失败：{type(e).__name__}: {e}")

    # 3) 抽取 KPI（失败则回退空 KPI，保证报告仍可产出）
    kpis = None
    if pdf_path is not None:
        try:
            kpis = extract_kpis_from_pdf(
                pdf_path=pdf_path, company_name=name, stock_code=code, report_year=y
            )
            steps.append(
                f"PDF 抽取完成，置信度 {kpis.extraction_confidence:.2f}，"
                f"备注 {len(kpis.notes)} 条"
            )
        except Exception as e:  # noqa: BLE001
            problems.append(f"PDF 抽取失败（已回退为空 KPI）：{type(e).__name__}: {e}")
    if kpis is None:
        kpis = ESGKPIs(
            company_name=name,
            stock_code=code,
            report_year=y,
            source_pdf=str(pdf_path) if pdf_path else "",
            notes=["kpi extraction skipped or failed"],
        )

    # 4) 多源采集 + 生成报告
    try:
        aggregate = _collect_aggregate(ticker, name, code, y, from_date, to_date)
        report = generate_report(
            aggregate=aggregate, kpis=kpis, use_llm_narrative=bool(llm)
        )
        try:
            save_report(report)
        except Exception:  # noqa: BLE001
            pass
        steps.append(f"报告生成完成，数据质量 {report.overall_data_quality:.0%}，"
                     f"章节 {len(report.sections)} 个")
    except Exception as e:  # noqa: BLE001
        logging.exception("admin_report 生成失败")
        err = f"{type(e).__name__}: {e}"
        return HTMLResponse(
            _admin_report_form(token, f"报告生成失败：{err}"), status_code=500
        )

    step_html = "".join(f"<div>· {_html.escape(s)}</div>" for s in steps)
    info_html = (
        '<div class="info"><b>公开数据版</b>'
        "<div>· 本报告仅含公开数据：公司信息、Yahoo 评级、SBTi 目标、"
        "多机构评级、国家排放基准</div>"
        "<div>· 不含港交所报告正文中的排放、能耗、员工等数字</div>"
        "<div>· 如需完整版，请在首页填写该公司的 ESG 报告 PDF 直链后重新生成</div>"
        "</div>"
        if public_only
        else ""
    )
    warn_html = (
        '<div class="warn"><b>需要注意</b>'
        + "".join(f"<div>· {_html.escape(p)}</div>" for p in problems)
        + "</div>"
        if problems
        else ""
    )
    md = report.markdown

    return HTMLResponse(f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>{_html.escape(report.title)}</title><style>{_ADMIN_CSS}</style></head><body><div class="wrap">
<h1>{_html.escape(report.title)}</h1>
<p class="note">{_html.escape(report.company_name)} · {report.stock_code} · {report.report_year} ·
生成于 {report.generated_at}</p>
<div class="card" style="font-size:12.5px;color:#3A403B">{step_html}</div>
{info_html}
{warn_html}
<div style="margin-bottom:12px">
  <button onclick="dlMd()">下载 Markdown</button>
  <a href="/admin/report?token={_html.escape(token)}" class="btn2"
     style="display:inline-block;padding:10px 18px;border-radius:7px;text-decoration:none;
            font-size:13px;margin-left:8px">再生成一份</a>
  <a href="/admin/leads?token={_html.escape(token)}"
     style="margin-left:14px;font-size:13px">留资线索 →</a>
</div>
<pre id="md">{_html.escape(md)}</pre>
<script>
function dlMd() {{
  const t = document.getElementById('md').textContent;
  const b = new Blob([t], {{type: 'text/markdown;charset=utf-8'}});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(b);
  a.download = '{report.stock_code}_{report.report_year}_ESG报告.md';
  a.click();
}}
</script>
</div></body></html>""")


@app.get("/api/diagnose/listed", tags=["diagnose"])
def diagnose_listed_company(
    ticker: str = Query(..., description="Yahoo ticker，如 00700.HK"),
    company_name: str = Query(..., description="公司全称（中文或英文）"),
    stock_code: str = Query(..., description="港交所代码，如 00700"),
    year: int = Query(default=date.today().year),
):
    """上市公司快速诊断（获客钩子）。

    只聚合公开免费数据：Yahoo ESG 评分、SBTi 目标、新浪多机构评级、
    World Bank 国家基准、HKEX 最新 ESG 报告元数据。
    不下载 PDF、不调 LLM——1-3 秒完成。
    完整报告（对标差距 + 路线图 + LLM 叙述）需留资后人工生成。
    """
    errors: list[str] = []
    try:
        to_date = min(date(year, 12, 31), date.today()).isoformat()
        aggregate = _aggregate_cached(
            ticker, company_name, stock_code, year, f"{year - 1}-01-01", to_date,
            errors=errors,
        )
    except Exception as e:
        logging.warning("diagnose_listed 聚合失败: %s", e)
        errors.append(f"aggregate: {type(e).__name__}: {e}")
        aggregate = None

    summary = {
        "company": company_name,
        "ticker": ticker,
        "stock_code": stock_code,
        "year": year,
        "diagnosed_at": datetime.utcnow().isoformat() + "Z",
    }

    if aggregate:
        if aggregate.company:
            summary["industry"] = aggregate.company.industry or ""
            summary["sector"] = aggregate.company.sector or ""

        if aggregate.yahoo_esg:
            summary["yahoo_esg"] = {
                "environmental_score": aggregate.yahoo_esg.environmental_score,
                "social_score": aggregate.yahoo_esg.social_score,
                "governance_score": aggregate.yahoo_esg.governance_score,
                "total_score": aggregate.yahoo_esg.total_score,
                "rating": aggregate.yahoo_esg.rating,
            }

        if aggregate.sbti_target:
            summary["sbti"] = {
                "near_term_target_set": aggregate.sbti_target.near_term_target_set,
                "net_zero_target_set": aggregate.sbti_target.net_zero_target_set,
                "target_year_near_term": aggregate.sbti_target.target_year_near_term,
                "target_year_net_zero": aggregate.sbti_target.target_year_net_zero,
                "reduction_pct_near_term": aggregate.sbti_target.reduction_pct_near_term,
                "scope": aggregate.sbti_target.scope,
            }

        if aggregate.sina_esg:
            ratings = []
            for r in aggregate.sina_esg.ratings or []:
                ratings.append({
                    "agency": r.agency_name or "",
                    "rating": r.rating or "",
                    "esg_score": r.esg_score or "",
                    "environmental_score": r.environmental_score,
                    "social_score": r.social_score,
                    "governance_score": r.governance_score,
                    "date": r.rating_date or "",
                })
            summary["ratings"] = ratings

        if aggregate.country_emission and aggregate.country_emission.total_ghg:
            # World Bank total_ghg 单位是 MtCO2e，转为 kt
            summary["china_benchmark_kt"] = round(aggregate.country_emission.total_ghg * 1000, 1)

        if aggregate.hkex_reports:
            latest = max(aggregate.hkex_reports, key=lambda r: r.release_date)
            summary["latest_hkex_report"] = {
                "title": latest.report_title or "",
                "release_date": str(latest.release_date),
            }

        if aggregate.nzdpu_emissions:
            summary["nzdpu_scope"] = {
                "scope1": aggregate.nzdpu_emissions.scope1,
                "scope2": aggregate.nzdpu_emissions.scope2,
            }

    summary["next_step"] = "查看完整对标分析与改进路线图？留资即可获取"
    if errors:
        summary["source_errors"] = errors
    return summary


@app.get("/api/report/preview", tags=["diagnose"])
def report_preview(
    ticker: str = Query(..., description="Yahoo ticker，如 00700.HK"),
    company_name: str = Query("", description="公司名称"),
    stock_code: str = Query("", description="港交所代码，如 00700"),
    year: int = Query(0, description="报告年度，0 或非法值取上一年"),
    token: str = Query("", description="管理口令；填对则返回完整报告"),
    pdf_url: str = Query("", description="ESG 报告 PDF 直链，填了会从附录抽取排放等 KPI"),
):
    """上市公司报告「试读版」：只返回前两章，其余章节只给标题。

    默认用公开数据生成，约 3–5 秒；若传入 pdf_url，则下载该 PDF 并抽取正文数据。
    """
    from .reporter import split_markdown_sections

    code = (stock_code or ticker.split(".")[0]).strip()
    y = year
    if not y or y < 2000 or y > date.today().year + 1:
        y = date.today().year - 1
    name = company_name.strip() or f"{code}.HK"

    aggregate = _aggregate_cached(ticker, name, code, y, f"{y - 1}-01-01", f"{y}-12-31")

    kpis = None
    pdf_error = ""
    if pdf_url.strip():
        try:
            import httpx as _httpx

            with _httpx.Client(
                headers={"User-Agent": settings.user_agent},
                follow_redirects=True,
                timeout=120.0,
            ) as c:
                resp = c.get(pdf_url.strip())
                resp.raise_for_status()
            pdf_dir = settings.hkex_download_dir
            pdf_dir.mkdir(parents=True, exist_ok=True)
            pdf_path = pdf_dir / f"{code}_{y}_web.pdf"
            pdf_path.write_bytes(resp.content)
            kpis = extract_kpis_from_pdf(
                pdf_path=pdf_path, company_name=name, stock_code=code, report_year=y
            )
        except Exception as e:  # noqa: BLE001
            pdf_error = f"{type(e).__name__}: {e}"
            logging.warning("preview PDF 抽取失败: %s", e)

    if kpis is None:
        kpis = ESGKPIs(
            company_name=name,
            stock_code=code,
            report_year=y,
            source_pdf="",
            notes=["preview mode: public data only"],
        )
    report = generate_report(aggregate=aggregate, kpis=kpis, use_llm_narrative=False)

    sections = split_markdown_sections(report.markdown)
    # sections[0] 是标题与元信息，sections[1:] 才是正文章节；试读放前两章（含披露覆盖）
    free_count = len(sections) if _is_admin(token) else min(1, len(sections))
    preview_md = "\n\n".join(sections[:free_count])
    free_sections, locked_sections = _section_payload(report.markdown, free_count)

    return {
        "title": report.title,
        "company_name": report.company_name,
        "stock_code": report.stock_code,
        "report_year": report.report_year,
        "data_quality": report.overall_data_quality,
        "preview_markdown": preview_md,
        "sections": free_sections,
        "locked_sections": locked_sections,
        "free_sections": free_count,
        "total_sections": len(sections),
        "pdf_extracted": bool(pdf_url.strip()) and not pdf_error,
        "pdf_error": pdf_error,
        "full_markdown": report.markdown if _is_admin(token) else "",
        "disclaimer": "试读版基于公开数据，未包含披露正文数字；完整版需人工复核。",
    }


@app.get("/api/carbon/factors", tags=["carbon"])
def carbon_factors():
    """碳核算可用的燃料与电网排放因子，含来源与年份。"""
    from . import carbon

    return carbon.factors()


@app.post("/api/carbon/calculate", tags=["carbon"])
def carbon_calculate(payload: dict):
    """按活动数据计算范围一与范围二排放。"""
    from . import carbon

    return carbon.calculate(payload)


@app.get("/api/carbon/template", tags=["carbon"])
def carbon_template():
    """下载活动数据标准模板（CSV，含列头与示例行）。"""
    from . import carbon
    from fastapi.responses import Response

    return Response(
        content=carbon.activity_template_csv(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="carbon_activity_template.csv"'},
    )


@app.post("/api/carbon/calculate/batch", tags=["carbon"])
async def carbon_calculate_batch(file: UploadFile = File(...), grid: str = "CN_AVG"):
    """上传能源明细表（xlsx/csv），自动识别活动数据列并计算范围一/二/三排放。

    grid 可选：CLP / HKE / CN_AVG / custom（默认 CN_AVG）。
    返回中含 recognized（识别到的列）与 unrecognized（未识别的列名）。
    """
    from . import carbon

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="上传文件为空")
    # 上传的是「非上市企业ESG数据采集表」时，直接读 E 表活动数据/已填排放
    coll = carbon.parse_collection_bytes(data)
    if coll is not None:
        result = carbon.calculate_from_collection(coll, grid)
        result["filename"] = file.filename
        return result
    payload, recognized, unrecognized = carbon.parse_activity_bytes(data, file.filename or "")
    payload["grid"] = grid
    result = carbon.calculate(payload)
    result["recognized"] = recognized
    result["unrecognized"] = unrecognized
    result["filename"] = file.filename
    return result


@app.post("/api/carbon/export", tags=["carbon"])
def carbon_export(payload: dict, code: str = Query("", description="付费授权码（管理员口令亦可）")):
    """按碳核算结果生成已填好范围一/二/三的采集表（xlsx）供下载。

    碳核算计算与结果展示免费；导出物是采集表本体，与模板下载同属付费交付。
    """
    from . import carbon
    from fastapi.responses import Response

    if _license_plan(code) not in ("admin", "template"):
        raise HTTPException(
            status_code=402,
            detail={
                "code": "TEMPLATE_LOCKED",
                "message": "采集表导出需「完整采集表」授权码；计算结果仍可免费查看，报告码与润色版码不可通用。",
                "unlock_url": "/tools/collection-template?unlock=1#unlock",
            },
        )

    xlsx = carbon.build_filled_template(payload)
    return Response(
        content=xlsx,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="esg_collection_filled.xlsx"'},
    )


@app.get("/api/roadmap", tags=["diagnose"])
def agent_roadmap(
    ticker: str = Query(..., description="Yahoo ticker，如 00700.HK"),
    company_name: str = Query(""),
    stock_code: str = Query(""),
    year: int = Query(0),
):
    """按机构重点议题给出改进优先级（基于公开方法与 E/S/G 分项）。"""
    from . import roadmap as roadmap_mod

    code = (stock_code or ticker.split(".")[0]).strip()
    y = year if year and 2000 <= year <= date.today().year + 1 else date.today().year - 1
    name = company_name.strip() or f"{code}.HK"
    agg = _aggregate_cached(ticker, name, code, y, f"{y - 1}-01-01", f"{y}-12-31")

    ratings = []
    comps: dict[str, float] = {}
    if agg.sina_esg and agg.sina_esg.ratings:
        for r in agg.sina_esg.ratings:
            ratings.append({
                "agency": r.agency_name,
                "rating": r.rating,
                "date": r.rating_date,
            })
        for r in agg.sina_esg.ratings:
            if all(v is not None for v in (r.environmental_score, r.social_score, r.governance_score)):
                comps = {
                    "E": float(r.environmental_score),
                    "S": float(r.social_score),
                    "G": float(r.governance_score),
                }
                break
    return roadmap_mod.build(ratings, comps)


@app.get("/report/print", response_class=HTMLResponse, tags=["report"])
def report_print(
    ticker: str = Query(...),
    company_name: str = Query(""),
    stock_code: str = Query(""),
    year: int = Query(0),
    token: str = Query(""),
    pdf_url: str = Query(""),
):
    """A4 打印视图；浏览器可直接另存为 PDF。管理口令可打印完整版。"""
    from . import mdhtml

    data = report_preview(
        ticker=ticker, company_name=company_name, stock_code=stock_code,
        year=year, token=token, pdf_url=pdf_url,
    )
    md = data.get("full_markdown") or data["preview_markdown"]
    subtitle = f"{data['company_name']}（{data['stock_code']}）· {data['report_year']} 年"
    return mdhtml.print_page(data["title"], subtitle, md)


@app.post("/api/share", tags=["report"])
def create_share(payload: dict):
    """把报告正文存成只读分享页，返回链接。"""
    import json
    import tempfile
    import time
    import uuid

    markdown = (payload.get("markdown") or "").strip()
    if not markdown:
        raise HTTPException(status_code=400, detail="缺少报告内容")
    if len(markdown) > 400_000:
        raise HTTPException(status_code=413, detail="内容过长")

    token = uuid.uuid4().hex[:16]
    share_dir = Path(tempfile.gettempdir()) / "esg_shares"
    share_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "title": payload.get("title") or "ESG 报告",
        "subtitle": payload.get("subtitle") or "",
        "markdown": markdown,
        "created": time.time(),
    }
    (share_dir / f"{token}.json").write_text(
        json.dumps(record, ensure_ascii=False), encoding="utf-8"
    )
    return {"token": token, "path": f"/s/{token}", "expires_in": "服务重启后失效"}


@app.get("/s/{token}", response_class=HTMLResponse, tags=["report"])
def view_share(token: str):
    """只读分享页。"""
    import json
    import tempfile

    path = Path(tempfile.gettempdir()) / "esg_shares" / f"{token}.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="链接不存在或已失效")
    record = json.loads(path.read_text(encoding="utf-8"))
    from . import mdhtml

    return mdhtml.print_page(record["title"], record.get("subtitle", ""), record["markdown"])


@app.post("/api/diagnose/upload", tags=["diagnose"])
async def diagnose_uploaded_excel(
    file: UploadFile = File(..., description="填写完成的采集表（.xlsx）"),
    materiality_json: str = Form("", description="双重重要性评估 JSON"),
    token: str = Query("", description="管理口令；填对则返回完整报告"),
    code: str = Query("", description="完整诊断报告授权码；有效则返回全部章节"),
):
    """非上市企业快速诊断（获客钩子）。

    只做：解析 Excel → 计算完整度 → 列出必填缺失 → 行业分位概览。
    不调 LLM、不生成完整报告——1-2 秒完成。
    """
    import uuid

    from .benchmark import analyze, normalize_industry
    from .client_data import derive_metrics, load_client_excel

    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".xlsx", ".xlsm"):
        raise HTTPException(status_code=400, detail="仅支持 .xlsx / .xlsm 格式")

    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="文件超过 10MB")

    from .config import settings
    upload_dir = settings.cache_dir / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    target = upload_dir / f"{uuid.uuid4().hex}{suffix}"
    target.write_bytes(content)

    try:
        client = load_client_excel(target)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    key = normalize_industry(client.profile.industry) if client.profile.industry else None
    analysis = analyze(client, key, derive_metrics(client)) if key else None

    summary = {
        "company": client.profile.company_name,
        "industry": client.profile.industry,
        "report_year": client.profile.report_year,
        "employees": client.profile.employees,
        "revenue_million": client.profile.revenue_million,
        "diagnosed_at": datetime.utcnow().isoformat() + "Z",
    }

    if analysis:
        # 复用 benchmark.analyze 已算出的完整度和缺失
        summary["completeness_pct"] = round(analysis.completeness * 100, 1)
        summary["missing_required_count"] = len(analysis.missing_required)
        summary["missing_required_codes"] = analysis.missing_required[:10]
        # 算 lagging 项：gap_pct 为负值（本企业落后于中位）
        lagging = [g for g in analysis.gaps if g.gap_pct is not None and g.gap_pct < 0]
        summary["gap_overview"] = {
            "total_metrics": len(analysis.gaps),
            "lagging_count": len(lagging),
            "worst_5": [
                {"code": g.code, "gap_pct": round(g.gap_pct, 1)}
                for g in sorted(lagging, key=lambda x: x.gap_pct)[:5]
            ],
        }

        # 生成报告正文（不调 LLM），但只下发前两章，其余章节需付费/留资
        materiality = _parse_materiality(materiality_json)
        try:
            from .client_report import build_client_report

            report = build_client_report(
                analysis, use_llm_narrative=False, materiality=materiality
            )
            full_access = _license_plan(code) in ("admin", "report")
            free_count = 10**6 if (full_access or _is_admin(token)) else 1
            parts = _section_payload(report.markdown, free_count)
            free_sections, locked_sections = parts
            summary["full_access"] = bool(full_access or _is_admin(token))
            summary["report_title"] = report.title
            summary["data_quality"] = report.overall_data_quality
            summary["sections"] = free_sections
            summary["locked_sections"] = locked_sections
            summary["free_sections"] = len(free_sections)
            summary["total_sections"] = len(free_sections) + len(locked_sections)
            summary["preview_markdown"] = "\n\n".join(
                s["markdown"] for s in free_sections
            )
        except Exception as e:  # noqa: BLE001
            logging.warning("diagnose_upload 生成报告失败: %s", e)

    summary["next_step"] = "查看 3 家同行业对标 + 详细差距分析 + A 级改进路线图？留资即可获取"
    return summary
