"""每日生成一期「上市公司 ESG 报告拆解」。

一条命令跑完整个流程（现有 08:00 定时任务直接调用）：
    python -m v2.scripts.daily_update

流程：
    1. 从港交所公开证券名单里取一家尚未拆解过的公司
    2. 在披露易检索它最新的一份 ESG/可持续报告（或最近年报）
    3. 下载 PDF，提取书签、章节页码、披露框架与鉴证等级
    4. 抓取新浪财经公开评级快照（接口没有的机构不补值）
    5. 生成 v2/content/daily/<日期>-<代码>.json

约束：
    - 只用公开渠道，评级不编造
    - 已存在的文章只读不写；同一天已有文章则直接退出
    - 列表、sitemap、RSS 都从 daily 目录实时读取，新文件写入后自动出现
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from datetime import date
from pathlib import Path

from .build_daily import parse_rating_date
from .fetch_esg_ratings import fetch_snapshot
from .hkex_source import HkexSource, download_pdf, load_universe
from .report_facts import READING_ORDER, extract_facts
from ..app.indexnow import episode_url, submit_safely

ROOT = Path(__file__).resolve().parents[2]
DAILY_DIR = ROOT / "v2" / "content" / "daily"
RATINGS_DIR = ROOT / "v2" / "content" / "ratings"
STATE_FILE = ROOT / "v2" / "content" / "daily_state.json"

STALE_DAYS = 365

INDUSTRY_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("银行", ("銀行", "银行", "bank")),
    ("保险", ("保險", "保险", "insurance", "友邦", "平安")),
    ("房地产", ("地產", "地产", "置業", "置业", "房地產", "房地产", "新鴻基", "新鸿基", "恒基", "長實", "长实")),
    ("医药", ("醫藥", "医药", "藥業", "药业", "生物", "製藥", "制药", "醫療", "医疗", "石藥", "石药")),
    ("能源", ("能源", "石油", "天然氣", "天然气", "煤", "油氣", "油气", "電力", "电力", "發電", "发电", "中電", "中电")),
    ("科技", ("科技", "軟件", "软件", "騰訊", "腾讯", "阿里巴巴", "小米", "美團", "美团", "網易", "网易", "快手", "京東", "京东")),
    ("物流", ("物流", "航運", "航运", "港口", "運輸", "运输", "海控", "貨櫃", "货柜")),
    ("汽车", ("汽車", "汽车", "吉利", "比亞迪", "比亚迪", "蔚來", "蔚来", "小鵬", "小鹏")),
    ("食品饮料", ("食品", "飲料", "饮料", "啤酒", "乳業", "乳业", "農夫山泉", "农夫山泉", "蒙牛", "華潤啤酒", "华润啤酒")),
    ("公用事业", ("燃氣", "燃气", "水務", "水务", "公用")),
    ("制造业", ("製造", "制造", "工業", "工业", "電子", "电子", "機械", "机械", "偉易達", "伟易达")),
]


def _short(text: str, limit: int = 40) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _stable_pick(candidates: list[str], seed: str) -> str:
    """同一家公司/日期稳定选一个角度，避免每日标题重复。"""
    digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()
    return candidates[int(digest, 16) % len(candidates)]


def infer_industry(name: str, title: str = "") -> str:
    haystack = f"{name} {title}".lower()
    for industry, keys in INDUSTRY_KEYWORDS:
        if any(k.lower() in haystack for k in keys):
            return industry
    return "综合"


def load_existing() -> list[dict]:
    if not DAILY_DIR.exists():
        return []
    episodes = []
    for path in sorted(DAILY_DIR.glob("*.json")):
        try:
            episodes.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[WARN] 跳过无法读取的往期文件 {path.name}: {exc}", file=sys.stderr)
    return episodes


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {"cursor": 0}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def build_reading_map(facts: dict) -> list[dict]:
    rows: list[dict] = []
    topics = facts["topics"]
    for key in READING_ORDER:
        topic = topics[key]
        if not topic["page"]:
            continue
        locator = f"PDF p{topic['page']}"
        outline_title = topic.get("outline_title")
        if outline_title and outline_title.lower() != topic["label"].lower():
            locator += f" · {_short(outline_title, 28)}"
        rows.append(
            {
                "section": topic["label"],
                "locator": locator,
                "look_for": topic["look_for"],
                "clause": topic["clause"],
            }
        )
        if len(rows) >= 6:
            break

    if len(rows) < 3:
        used = {r["section"] for r in rows}
        for item in facts["outline"]:
            if len(rows) >= 5:
                break
            if not item["page"] or item["title"] in used:
                continue
            rows.append(
                {
                    "section": item["title"],
                    "locator": f"PDF p{item['page']}",
                    "look_for": "按书签核对这一章的起止范围",
                    "clause": "—",
                }
            )

    if not rows:
        rows.append(
            {
                "section": "报告全文",
                "locator": "—",
                "look_for": "PDF 文本层不可检索，需要按目录人工定位",
                "clause": "—",
            }
        )
    return rows


def _rating_rows(snapshot: dict, today: date) -> list[dict]:
    ratings = []
    for item in snapshot.get("ratings", []):
        parsed = parse_rating_date(item.get("rating_date"))
        ratings.append({**item, "stale": bool(parsed and (today - parsed).days > STALE_DAYS)})
    return ratings


def _msci_band(rating: str | None) -> str:
    value = (rating or "").strip().upper()
    if value in ("AAA", "AA"):
        return "领先"
    if value in ("A", "BBB", "BB"):
        return "平均"
    if value in ("B", "CCC"):
        return "落后"
    return "未分档"


def build_rating_read(ratings: list[dict], snapshot: dict) -> str:
    if not ratings:
        return (
            "本期评级接口未返回可用结果。没有公开评级不等于评级差，也不能据此推断档位；"
            "页面只保留空快照，不做补值。"
        )
    msci = next((r for r in ratings if r.get("agency") == "MSCI"), None)
    parts = [f"本期快照抓取于 {snapshot.get('fetched_at')}，共 {len(ratings)} 家机构有公开结果。"]
    if msci:
        parts.append(
            f"MSCI 为 {msci['rating']}（{msci.get('rating_date') or '日期未返回'}），"
            f"按七档口径属于{_msci_band(msci['rating'])}档。"
        )
    else:
        parts.append("接口没有返回 MSCI 结果，不能据此推断评级高低。")
    others = [
        f"{r['agency']} {r['rating']}" for r in ratings if r.get("agency") != "MSCI"
    ][:5]
    if others:
        parts.append("其余机构：" + "、".join(others) + "。")
    stale = sum(1 for r in ratings if r["stale"])
    if stale:
        parts.append(f"其中 {stale} 家结果超过 {STALE_DAYS} 天，只作历史参考。")
    parts.append(
        "不同机构的行业调整、指标权重与数据年份不同，字母与分数不可横向比较；"
        "这里只并列呈现，不替机构下结论。"
    )
    return "".join(parts)


def build_episode(
    *,
    code: str,
    company: str,
    industry: str,
    report: dict,
    facts: dict,
    snapshot: dict,
    episode_date: date,
    previous_angle: str | None = None,
) -> dict:
    ratings = _rating_rows(snapshot, episode_date)
    msci = next((r for r in ratings if r.get("agency") == "MSCI"), None)
    topics = facts["topics"]
    found = [(key, topics[key]) for key in READING_ORDER if topics[key]["page"]]
    missing = [topics[key]["label"] for key in READING_ORDER if not topics[key]["page"]]
    page_of = {key: topics[key]["page"] for key in topics}

    kind = facts["report_kind"]
    outline_n = facts["outline_count"]
    pages = facts["pages"]
    reading_map = build_reading_map(facts)
    map_n = len(reading_map)
    located_labels = [t["label"] for _, t in found]
    assurance_level = facts.get("assurance_level") or "未检出独立鉴证声明"

    # 角度池：用报告自身特征组合，并避开上一期用过的角度，避免每天标题重复
    angle_candidates: list[str] = []
    if kind == "整合年报":
        angle_candidates.append("ESG 写在年报里：先定位，再判断")
    if pages >= 150:
        angle_candidates.append(f"{pages} 页、{map_n} 个定位点：先搭骨架再读数字")
    if outline_n:
        angle_candidates.append(f"{outline_n} 条书签：把报告拆成 {map_n} 个定位点")
    if facts.get("assurance_level"):
        angle_candidates.append("有鉴证的数据，先核对鉴证范围")
    if page_of.get("scope3"):
        angle_candidates.append(f"范围三在哪一页：{industry}的价值链边界")
    if page_of.get("board"):
        angle_candidates.append("董事会声明：三句话判断是否真的在管")
    if len(located_labels) >= 2:
        angle_candidates.append(f"从{located_labels[0]}到{located_labels[-1]}：报告骨架怎么搭")
    if not angle_candidates:
        angle_candidates.append("从目录到数据表：一份 ESG 报告的读法")
    angle = _stable_pick(angle_candidates, f"{episode_date.isoformat()}-{code}")
    if previous_angle and angle == previous_angle and len(angle_candidates) > 1:
        angle = angle_candidates[(angle_candidates.index(angle) + 1) % len(angle_candidates)]

    if facts["has_text"]:
        lead = f"{company}这份《{_short(report['title'], 46)}》共 {pages} 页，类型判断为{kind}"
        lead += f"，可读取 {outline_n} 条带页码的书签。" if outline_n else "，PDF 没有可用书签。"
        if found:
            points = "、".join(f"{t['label']} p{t['page']}" for _, t in found[:4])
            hook = lead + f"我们先不从头读，用 {map_n} 个定位点（{points}）搭结构，再对照 {len(ratings)} 家机构的公开评级。"
        else:
            hook = lead + "全文关键词没有定位到稳定章节，这期先练「确认文件与目录」，不做数据判断。"
    else:
        hook = (
            f"{company}这份《{_short(report['title'], 46)}》共 {pages} 页，但 PDF 文本层无法检索。"
            "这期只做一件事：确认文件类型、目录结构与披露框架，页码留给人工核对。"
        )

    why = (
        f"选这份报告，是因为它同时提供了三个可练习的点：{kind}的文件结构、"
        f"{map_n} 个可核对章节（{'、'.join(located_labels[:3]) or '目录与数据表'}）、"
        f"{len(ratings)} 家机构的公开评级。{industry}行业的读者可以把同一套定位动作复用到其他公司。"
    )
    if not ratings:
        why = (
            f"选这份报告，是因为它提供了{kind}的文件结构与 {map_n} 个可核对章节；"
            f"本期没有公开评级，练习重点放在报告本身。"
        )

    found_desc = "、".join(f"{t['label']} p{t['page']}" for _, t in found) or "无"
    missing_desc = "、".join(missing) if missing else "无"
    observations = [
        f"《{report['title']}》由港交所披露易于 {report['release'].isoformat()} 公布，共 {pages} 页，"
        f"类型判断为{kind}；可读取带页码的书签 {outline_n} 条。",
        f"关键词定位结果：{found_desc}。未定位：{missing_desc}。页码为 PDF 页序，需与报告目录核对。",
        f"文本中检出：{'、'.join(facts['standards']) or '未检出常见披露框架名称'}；"
        f"鉴证：{assurance_level}。",
    ]
    if page_of.get("scope3"):
        observations.append(
            f"范围三内容出现在 p{page_of['scope3']}。{industry}公司的价值链边界通常比直接排放更关键，"
            "先确认报告覆盖了哪几类，再看每一类是否给出数字、方法和同比解释。"
        )
    else:
        observations.append(
            "未定位到范围三页码，可能是文本层限制，也可能报告没有单列；不能据此判断公司没有披露。"
        )
    observations.append(
        f"评级快照共 {len(ratings)} 家机构有结果"
        + (f"，MSCI 为 {msci['rating']}（{msci.get('rating_date') or '日期未返回'}）" if msci else "，接口未返回 MSCI")
        + f"；{sum(1 for r in ratings if r['stale'])} 家结果超过 {STALE_DAYS} 天。"
    )

    board_page = page_of.get("board")
    materiality_page = page_of.get("materiality")
    scope3_page = page_of.get("scope3")
    assurance_page = page_of.get("assurance")
    employee_page = page_of.get("employee")
    energy_page = page_of.get("energy")
    governance_page = page_of.get("governance")
    supply_page = page_of.get("supply")

    qa_pool: list[dict] = []
    if board_page:
        qa_pool.append(
            {
                "q": f"董事会声明在 p{board_page}。它有没有同时交代「谁监督、怎么监督、目标怎么检讨」？",
                "a": (
                    "先找三类句子：谁监督（董事会/委员会）、怎么监督（会议频率、风险是否纳入 ERM）、"
                    "目标怎么检讨（年度 KPI、是否与薪酬挂钩）。三句都齐才算完整；只有愿景和项目介绍，"
                    f"就记为「部分覆盖」。本期定位到 p{board_page}，具体表述要按该页核对，"
                    "不能因为有一页声明就给满分。"
                ),
            }
        )
    if materiality_page:
        qa_pool.append(
            {
                "q": f"重要性矩阵在 p{materiality_page}。哪三个议题被推到最前？它们分别对应哪一章、哪组 KPI？",
                "a": (
                    "先读横纵轴（影响重要性/财务重要性），再读矩阵旁的变化说明；把前三个议题抄下来，"
                    "回目录找对应章节和数据表。矩阵只说明优先级，不说明绩效好坏；不要用议题位置代替 KPI。"
                ),
            }
        )
    if scope3_page:
        qa_pool.append(
            {
                "q": f"范围三出现在 p{scope3_page}。它列了几类、哪几类只有方法没有数字、哪几类同比波动最大？",
                "a": (
                    "先做一张表：类别 / 方法 / 2025 数字 / 2024 数字 / 是否鉴证。支出法、平均数据法、"
                    "供应商实测要分开；再对波动最大的类别回脚注找原因（项目阶段、纳入主体、方法变化）。"
                    "若只有类别名称没有 tCO2e，不能当作已核算。"
                ),
            }
        )
    if assurance_page:
        qa_pool.append(
            {
                "q": f"鉴证报告在 p{assurance_page}。哪些数字可以写「经第三方鉴证」，哪些只能写「企业披露」？",
                "a": (
                    "先找带 * 的指标清单、鉴证标准（ISAE 3000/3410 等）和保证等级；只有清单内、"
                    "等级明确的数字才能写「经鉴证」，其余写「企业披露、未经独立鉴证」。"
                ),
            }
        )
    if employee_page:
        qa_pool.append(
            {
                "q": f"员工数据在 p{employee_page}。女性占比、管理层女性占比、流失率和培训时数，哪两个最容易混用？",
                "a": (
                    "整体女性占比不能代替管理层女性占比；总流失不能代替自愿流失；平均培训时数要看清分母"
                    "是全员还是有权限人群。先把定义和分母抄下来，再比较同比。"
                ),
            }
        )
    if energy_page:
        qa_pool.append(
            {
                "q": f"能源数据在 p{energy_page}。总能耗、强度、可再生占比，三者为什么会给出不同结论？",
                "a": (
                    "总能耗看规模，强度看效率，可再生占比看结构；业务扩张时总量可能上升但强度下降。"
                    "引用前先确认分母（GFA/收入/产量）和可再生口径（自建、PPA、REC）。"
                ),
            }
        )
    if governance_page:
        qa_pool.append(
            {
                "q": f"治理章节在 p{governance_page}。反腐败培训覆盖率、举报案件数、结案数，哪一项最能说明执行？",
                "a": (
                    "制度看有没有政策与培训，执行看案件受理、结案和整改；培训覆盖率只说明触达，"
                    "不说明有效。把三者并列，再看是否披露处罚与整改结果。"
                ),
            }
        )
    if supply_page:
        qa_pool.append(
            {
                "q": f"供应链在 p{supply_page}。供应商评估覆盖率、重大不符合项、整改关闭率，先看哪一个？",
                "a": (
                    "先看评估覆盖率（分母），再看重大不符合项（风险），最后看整改关闭率（闭环）；"
                    "只看覆盖率高会被「评估了但没整改」误导。"
                ),
            }
        )

    if len(qa_pool) >= 2:
        start = int(hashlib.sha1(f"qa-{episode_date.isoformat()}-{code}".encode("utf-8")).hexdigest(), 16) % len(qa_pool)
        picked = [qa_pool[start], qa_pool[(start + 1) % len(qa_pool)]]
    elif qa_pool:
        picked = [qa_pool[0]]
    else:
        picked = []
    while len(picked) < 2:
        picked.append(
            {
                "q": "报告有没有披露范围一/二/三的完整数据表？如果没有，缺口写在哪一页？",
                "a": (
                    "先找排放表；没有表就看数据附录。只有叙述没有数字时，不能把「已披露」当成「已核算」，"
                    "要在笔记里标明缺口，并说明是文本层限制还是报告没有单列。"
                ),
            }
        )

    if msci:
        q3 = (
            f"MSCI 为 {msci['rating']}（{msci.get('rating_date') or '日期未返回'}）。"
            "它能不能和国内机构的字母直接比较？"
        )
    else:
        q3 = "本期没有 MSCI 公开结果，能否据此判断公司评级高低？"
    assurance_note = (
        f"本期鉴证为{assurance_level}（p{assurance_page}）" if assurance_page else f"本期鉴证为{assurance_level}"
    )
    a3 = (
        "不能直接比较。先分清机构在量什么：MSCI 是行业相对的 ESG 风险/机会档位，"
        "国内机构多为覆盖范围、行业调整不同的另一把尺。写法是并列机构、日期、分项，再回到报告原始 KPI；"
        f"{assurance_note}，鉴证结论也不能替代评级。"
    )
    questions = picked + [{"q": q3, "a": a3}]

    skills = [
        {
            "name": "报告类型与边界",
            "how": "先看标题、报告期、运营控制边界和覆盖实体，再决定哪些数据能横向比较。",
            "example": f"本期是{kind}，共 {pages} 页；引用排放、员工或废弃物前，先回到该表的脚注确认分母。",
            "practice": "拿到新报告，先用三行写下「报告期 / 边界 / 覆盖实体」，再翻数据表。",
        },
        {
            "name": "关键词定位 + 目录复核",
            "how": "用中英文关键词找候选页，再回书签或目录核对章节起止；关键词会误命中前置说明。",
            "example": f"本期定位到{'、'.join(located_labels[:4]) or '目录与数据表'}；鉴证报告这类独立章节优先信书签。",
            "practice": "同一关键词至少找两页：一页正文、一页目录；对不上就以目录为准。",
        },
        {
            "name": "范围三对账",
            "how": "列类别、看方法、看单位、看同比、看鉴证；五件事缺一不可。",
            "example": (
                f"范围三在 p{scope3_page}；先数类别，再看每一类有没有 tCO2e、用什么方法、同比为什么变。"
                if scope3_page
                else "本期未定位到范围三；先确认是文本层限制还是报告没有单列。"
            ),
            "practice": "做一张 15 行表：类别 / 方法 / 2025 / 2024 / 是否鉴证 / 波动原因。",
        },
        {
            "name": "评级分层",
            "how": "先问机构在量什么，再看日期与分项，最后回到原始 KPI；不同机构的字母和分数不换算。",
            "example": (
                f"本期 {len(ratings)} 家机构有结果"
                + (f"，MSCI 为 {msci['rating']}" if msci else "")
                + "；把机构、日期、分项并列，不做跨机构排序。"
            ),
            "practice": "做三列对照：机构 / 它在量什么 / 我能回到报告哪一页。",
        },
        {
            "name": "鉴证范围核对",
            "how": "找鉴证标准、保证等级、结论措辞和带 * 的指标清单；只有清单内的数字才算被鉴证。",
            "example": f"本期鉴证：{assurance_level}"
            + (f"（p{assurance_page}）" if assurance_page else "")
            + "；未打 * 的数字写「未经独立鉴证」。",
            "practice": "引用任何数字前，先确认它有没有 *；没有 * 就标注来源与限制。",
        },
    ]

    if not facts["has_text"]:
        takeaways = ["文本层不可检索时，先读目录与框架，再决定哪些页码值得人工翻。"]
    elif kind == "整合年报":
        takeaways = ["先确认文件类型，再谈章节与页码；否则越读越乱。"]
    elif page_of.get("scope3"):
        takeaways = [
            f"{industry}公司的碳，大半在价值链里；先把边界和方法读对，再谈减排。",
            "范围三不是一张总表，而是十几套方法；先问每一类怎么算。",
            "同比降了不等于减排了；先把项目阶段、纳入主体、方法变化拆开。",
        ]
    elif facts.get("assurance_level"):
        takeaways = ["看到「鉴证」先问等级和范围，再引用数字。"]
    elif not outline_n:
        takeaways = ["没有书签不是障碍，关键词加目录同样能定位。"]
    else:
        takeaways = ["先定位，再判断；报告不是从头读到尾的。"]
    takeaway = _stable_pick(takeaways, f"takeaway-{code}")

    return {
        "slug": f"{episode_date.isoformat()}-{code}",
        "date": episode_date.isoformat(),
        "code": code,
        "company": company,
        "industry": industry,
        "angle": angle,
        "hook": hook,
        "why": why,
        "reading_map": reading_map,
        "observations": observations,
        "rating_read": build_rating_read(ratings, snapshot),
        "questions": questions,
        "skills": skills,
        "takeaway": takeaway,
        "report": {
            "title": report["title"],
            "release_date": report["release"].isoformat(),
            "url": report["url"],
            "pages": pages,
            "source": "港交所披露易",
        },
        # 每期独立页的 title/description；后续可人工改写为更贴搜索词的版本
        "seo": {
            "title": f"{company}（{code}）ESG 报告拆解：{angle}",
            "description": (
                f"{company}（{code}）《{report['title']}》拆解：报告阅读地图、章节页码与公开评级快照"
                + (f"，MSCI {msci['rating']}" if msci else "")
                + "，并说明不同机构评级口径的差异。"
            ),
        },
        "ratings": ratings,
        "rating_meta": {
            "count": len(ratings),
            "stale_count": sum(1 for r in ratings if r["stale"]),
            "msci": None
            if msci is None
            else {"rating": msci["rating"], "date": msci.get("rating_date")},
            "fetched_at": snapshot.get("fetched_at"),
            "source": snapshot.get("source"),
            "source_url": snapshot.get("source_url"),
            "note": snapshot.get("note"),
        },
    }


def _try_candidate(
    source: HkexSource,
    item: dict,
    today: date,
    max_downloads: int,
    downloads: list[int],
) -> tuple[dict, dict, dict] | None:
    code = item["code"]
    try:
        report = source.latest_report(code, today)
    except Exception as exc:  # noqa: BLE001 - 单家检索失败不应中断整轮
        print(f"[FAIL] {code} {item['name']}: 披露易检索失败：{exc}")
        return None
    if report is None:
        print(f"[SKIP] {code} {item['name']}: 近三年没有可用 ESG/年报")
        return None
    if downloads[0] >= max_downloads:
        return None
    downloads[0] += 1

    with tempfile.TemporaryDirectory(prefix="esg-daily-") as tmp:
        target = Path(tmp) / f"{code}_{report['release'].isoformat()}.pdf"
        print(f"[GET ] {code} {item['name']}: {report['title']} ({report['release']})")
        try:
            download_pdf(report["url"], target)
            facts = extract_facts(target, report["title"])
        except Exception as exc:  # noqa: BLE001
            print(f"[FAIL] {code} PDF 下载或解析失败：{exc}")
            return None

    if facts["pages"] == 0 or (not facts["has_text"] and not facts["outline_count"]):
        print(f"[SKIP] {code} PDF 无可读文本与书签，换下一家")
        return None
    return item, report, facts


def select_company(
    source: HkexSource,
    universe: list[dict],
    covered: set[str],
    state: dict,
    today: date,
    max_scan: int,
    max_downloads: int,
    forced_code: str | None,
) -> tuple[dict, dict, dict] | None:
    downloads = [0]

    if forced_code:
        item = next((x for x in universe if x["code"] == forced_code), None)
        if item is None:
            item = {"code": forced_code, "name": forced_code, "board": "—"}
        return _try_candidate(source, item, today, max_downloads, downloads)

    start = int(state.get("cursor", 0)) % max(len(universe), 1)
    for offset in range(min(max_scan, len(universe))):
        index = (start + offset) % len(universe)
        item = universe[index]
        state["cursor"] = (index + 1) % len(universe)
        if item["code"] in covered:
            continue
        print(f"[SCAN] {item['code']} {item['name']}")
        result = _try_candidate(source, item, today, max_downloads, downloads)
        if result is not None:
            return result
        if downloads[0] >= max_downloads:
            print(f"[STOP] 已尝试 {max_downloads} 份 PDF，仍未得到可解析报告")
            break
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成今日的港股 ESG 报告拆解")
    parser.add_argument("--date", help="发布日期，默认今天；仅用于补跑或测试")
    parser.add_argument("--code", help="指定股票代码（测试或补录），跳过自动选择")
    parser.add_argument("--max-scan", type=int, default=25, help="最多检查多少家公司")
    parser.add_argument("--max-downloads", type=int, default=3, help="最多下载多少份 PDF")
    parser.add_argument("--refresh-universe", action="store_true", help="强制刷新港交所证券名单")
    parser.add_argument("--dry-run", action="store_true", help="只生成预览，不写入文件")
    args = parser.parse_args(argv)

    episode_date = date.fromisoformat(args.date) if args.date else date.today()
    existing = load_existing()
    covered = {ep.get("code") for ep in existing if ep.get("code")}
    same_day = [ep for ep in existing if ep.get("date") == episode_date.isoformat()]

    if same_day and not args.code:
        print(f"{episode_date} 已有 {len(same_day)} 期，今日不重复生成：{same_day[0].get('slug')}")
        return 0
    if same_day and args.code and not args.dry_run:
        print(f"{episode_date} 已有文章，今日不重复生成；如需预览请加 --dry-run")
        return 0
    if args.code and args.code in covered:
        print(f"{args.code} 已经拆解过，不覆盖往期；如需换一家请去掉 --code")
        return 0

    universe = load_universe(force=args.refresh_universe)
    state = load_state()
    print(f"证券名单 {len(universe)} 家；已拆解 {len(covered)} 家；目标日期 {episode_date}")

    with HkexSource() as source:
        picked = select_company(
            source,
            universe,
            covered,
            state,
            episode_date,
            args.max_scan,
            args.max_downloads,
            args.code,
        )

    if picked is None:
        print("[FAIL] 本轮没有找到可用的新报告；已保存扫描游标，明日继续", file=sys.stderr)
        if not args.dry_run:
            state.update({"last_run": date.today().isoformat(), "last_result": "no_report"})
            save_state(state)
        return 2

    item, report, facts = picked
    code = item["code"]
    company = item["name"]
    industry = infer_industry(company, report["title"])

    try:
        snapshot = fetch_snapshot(code, company)
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] {code} 评级抓取失败：{exc}；本期按空快照发布")
        snapshot = {
            "code": code,
            "company": company,
            "fetched_at": date.today().isoformat(),
            "source": "新浪财经 ESG 公开数据",
            "source_url": "https://finance.sina.com.cn/",
            "note": "本次抓取失败，未获得公开评级；不补值、不推断。",
            "ratings": [],
        }
    if not snapshot.get("ratings"):
        cached = RATINGS_DIR / f"{code}.json"
        if cached.exists():
            snapshot = json.loads(cached.read_text(encoding="utf-8"))

    episode = build_episode(
        code=code,
        company=company,
        industry=industry,
        report=report,
        facts=facts,
        snapshot=snapshot,
        episode_date=episode_date,
        previous_angle=existing[-1].get("angle") if existing else None,
    )

    if args.dry_run:
        print("\n--- 预览 ---")
        print(json.dumps(
            {
                "slug": episode["slug"],
                "company": company,
                "industry": industry,
                "angle": episode["angle"],
                "hook": episode["hook"],
                "reading_map": episode["reading_map"],
                "ratings": episode["rating_meta"],
            },
            ensure_ascii=False,
            indent=2,
        ))
        print("--- 预览结束，未写入任何文件 ---")
        return 0

    RATINGS_DIR.mkdir(parents=True, exist_ok=True)
    target = DAILY_DIR / f"{episode['slug']}.json"
    DAILY_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("x", encoding="utf-8") as fh:
            json.dump(episode, fh, ensure_ascii=False, indent=2)
    except FileExistsError:
        print(f"[SKIP] {target.name} 已存在，拒绝覆盖", file=sys.stderr)
        return 0

    rating_file = RATINGS_DIR / f"{code}.json"
    if snapshot.get("ratings") or not rating_file.exists():
        rating_file.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")

    state.update(
        {
            "last_run": date.today().isoformat(),
            "last_result": "ok",
            "last_code": code,
            "last_slug": episode["slug"],
            "cursor": state.get("cursor", 0),
        }
    )
    save_state(state)
    # 通知 IndexNow（Bing 等）；失败只记日志，不中断发布
    submit_safely([episode_url(episode["slug"])], label=f"新一期 {episode['slug']}")
    print(f"\n[OK] 已发布 {episode['slug']}：{company} · {industry} · {episode['angle']}")
    print(f"     报告：{report['title']}（{report['release']}）")
    print(f"     评级：{len(episode['ratings'])} 家；文件：{target}")
    print("     列表、sitemap、RSS 均由 daily 目录实时读取，无需再构建。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
