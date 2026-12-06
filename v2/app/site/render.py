"""把内容渲染成带 SEO 元数据与结构化数据的静态 HTML。"""
from __future__ import annotations

import json
from datetime import date, datetime, time, timezone
from html import escape
from xml.sax.saxutils import escape as xml_escape

from . import content, distribution

SITE_NAME = "ESG 智能报告系统"
SITE_TAGLINE = "港股 ESG 报告 · 公开评级 · 可复用方法"
MAIN_SITE_URL = "/"  # 学习页与主站同域，返回主站即首页；独立部署时也由旧域名 301 到主站
ADSENSE_CLIENT = "ca-pub-5427045772881306"  # AdSense 发布商 ID，脚本必须放在 <head>
CSS_HREF = "/ui/site.css?v=20261126"  # 独立部署时的样式地址；并入主站时用 set_css_href 改写


def set_css_href(href: str) -> None:
    """切换样式表地址（主站下学习页用 /learn/site.css，避免与工具界面 /ui 冲突）。"""
    global CSS_HREF
    CSS_HREF = href


def esc(value) -> str:
    return escape(str(value if value is not None else ""), quote=True)


def _jsonld(obj) -> str:
    payload = json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")
    return f'<script type="application/ld+json">{payload}</script>'


def _short(text: str, limit: int = 110) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _ext_link(url: str, label: str, cls: str = "") -> str:
    class_attr = f' class="{cls}"' if cls else ""
    return (
        f'<a href="{esc(url)}"{class_attr} target="_blank" rel="noopener noreferrer">'
        f"{esc(label)}</a>"
    )


def layout(
    *,
    title: str,
    description: str,
    canonical: str,
    body: str,
    base: str,
    active: str = "",
    jsonld: list | None = None,
    og_type: str = "website",
    published: str | None = None,
) -> str:
    nav_items = [
        ("learn", "/learn", "学习中心"),
        ("daily", "/daily", "报告拆解"),
    ]
    nav = "".join(
        f'<a href="{href}" class="{"is-active" if key == active else ""}">{esc(label)}</a>'
        for key, href, label in nav_items
    )
    extra_meta = ""
    if published:
        extra_meta += f'\n<meta property="article:published_time" content="{esc(published)}">'
    scripts = "\n".join(_jsonld(x) for x in (jsonld or []))
    return f"""<!DOCTYPE html>
<html lang="zh-Hans">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(description)}">
<meta name="robots" content="index,follow,max-image-preview:large">
<link rel="canonical" href="{esc(canonical)}">
<meta property="og:site_name" content="{esc(SITE_NAME)}">
<meta property="og:locale" content="zh_CN">
<meta property="og:type" content="{esc(og_type)}">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(description)}">
<meta property="og:url" content="{esc(canonical)}">
<meta property="og:image" content="{esc(base)}/ui/og-default.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="ESG 智能报告系统：港股报告拆解、公开评级与方法">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{esc(title)}">
<meta name="twitter:description" content="{esc(description)}">
<meta name="twitter:image" content="{esc(base)}/ui/og-default.png">
<link rel="alternate" type="application/rss+xml" title="报告拆解 RSS" href="{esc(base)}/daily/feed.xml">
<link rel="stylesheet" href="{esc(CSS_HREF)}">{extra_meta}
<meta name="google-adsense-account" content="{ADSENSE_CLIENT}">
<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={ADSENSE_CLIENT}" crossorigin="anonymous"></script>
{scripts}
</head>
<body>
<a class="skip" href="#main">跳到正文</a>
<header class="site-header">
  <div class="wrap header-inner">
    <a class="brand" href="/learn" title="ESG 学习中心首页">
      <strong>ESG 智能报告系统</strong>
      <span>港股报告 · 学习与拆解</span>
    </a>
    <nav class="site-nav" aria-label="主导航">{nav}<a href="/daily/feed.xml" class="rss">RSS</a><a href="{esc(MAIN_SITE_URL)}" class="main-site" title="返回 ESG 智能报告系统主站首页">返回主站</a></nav>
  </div>
</header>
<main id="main" class="wrap">
{body}
</main>
<footer class="site-footer">
  <div class="wrap footer-inner">
    <div>
      <strong>{esc(SITE_NAME)}</strong>
      <p>{esc(SITE_TAGLINE)}。报告取自港交所披露易，评级只引用公开数据，不构成投资或合规建议。</p>
    </div>
    <div class="footer-links">
      <a href="{esc(MAIN_SITE_URL)}">返回主站</a>
      <a href="/learn">学习中心</a>
      <a href="/daily">报告拆解</a>
      <a href="/daily/feed.xml">RSS 订阅</a>
      <a href="/sitemap.xml">站点地图</a>
      <a href="/privacy">隐私政策</a>
    </div>
  </div>
</footer>
</body>
</html>"""


def _breadcrumb(items: list[tuple[str, str]]) -> tuple[str, dict]:
    links = "".join(
        f'<a href="{esc(url)}">{esc(label)}</a><span aria-hidden="true">/</span>'
        for label, url in items[:-1]
    )
    html = f'<nav class="breadcrumb" aria-label="面包屑">{links}<span>{esc(items[-1][0])}</span></nav>'
    data = {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "name": label, "item": url if url.startswith("http") else None}
            for i, (label, url) in enumerate(items)
        ],
    }
    for item in data["itemListElement"]:
        if item["item"] is None:
            item.pop("item")
    return html, data


def _rating_chip(ep: dict) -> str:
    msci = ep.get("rating_meta", {}).get("msci")
    if not msci:
        return '<span class="chip muted">无 MSCI 公开结果</span>'
    return f'<span class="chip">MSCI <strong>{esc(msci["rating"])}</strong> · {esc(msci["date"])}</span>'


def _episode_row(ep: dict) -> str:
    """单期摘要行，指向这一期的独立页面。"""
    d = date.fromisoformat(ep["date"])
    return f"""<a class="daily-row" href="/daily/{esc(ep['slug'])}">
  <div class="date-block"><span class="month">{d.month} 月</span><span class="day">{d.day:02d}</span><span class="year">{d.year}</span></div>
  <div class="row-main">
    <span class="row-kicker">{esc(ep['company'])} · {esc(ep.get('industry') or '港股')}</span>
    <h3>{esc(ep['angle'])}</h3>
    <p>{esc(_short(ep['hook'], 96))}</p>
  </div>
  <div class="row-side">{_rating_chip(ep)}</div>
</a>"""


def render_learn_index(base: str) -> str:
    stats = content.site_stats()
    paths = content.learn_paths()
    episodes = content.daily_episodes()[:3]
    cards = "".join(
        f"""<a class="path-card" href="/learn/{esc(p['slug'])}">
  <span class="path-index">0{esc(p['order'])}</span>
  <h3>{esc(p['title'])}</h3>
  <p>{esc(p['subtitle'])}</p>
  <div class="card-meta"><span>{esc(p['duration'])}</span><span>{len(p['modules'])} 个模块</span></div>
  <span class="card-cta">查看路径 →</span>
</a>"""
        for p in paths
    )
    latest = "".join(_episode_row(e) for e in episodes)
    body = f"""
<section class="hero">
  <p class="kicker">给零背景转行者与 ESG 咨询新人</p>
  <h1>学会读一份上市公司 ESG 报告，<br>并说清它为什么被这样评级。</h1>
  <p class="lead">五条学习路径，覆盖核心知识、沟通与英语、工具、作品集与证书；每日拆解栏目用真实的港股报告做练习，报告来自港交所披露易，评级只引用公开数据。</p>
  <div class="hero-actions">
    <a class="btn primary" href="/daily">从今日拆解开始</a>
    <a class="btn ghost" href="/learn/esg-core">看核心知识路径</a>
  </div>
  <dl class="hero-stats">
    <div><dt>{stats['paths']}</dt><dd>条学习路径</dd></div>
    <div><dt>{stats['episodes']}</dt><dd>期报告拆解</dd></div>
    <div><dt>{stats['companies']}</dt><dd>家港股公司</dd></div>
    <div><dt>{stats['agencies']}</dt><dd>家评级机构</dd></div>
  </dl>
</section>

<section class="section">
  <div class="section-head"><h2>五条路径，按顺序走</h2><p>每条路径都有明确产出，不做无结果的阅读。</p></div>
  <div class="path-grid">{cards}</div>
</section>

<section class="section">
  <div class="section-head"><h2>怎么用这个站</h2><p>一次 30 分钟，完成一个闭环。</p></div>
  <ol class="steps">
    <li><strong>读结构</strong><span>先确认报告类型、范围与鉴证，再看目录。</span></li>
    <li><strong>找证据</strong><span>按条款定位董事会声明、重要性、数据表与索引。</span></li>
    <li><strong>看评级</strong><span>先看日期与机构，再解释档位差异。</span></li>
    <li><strong>写下来</strong><span>三条事实、两个疑问、一个可复用方法。</span></li>
  </ol>
</section>

<section class="section">
  <div class="section-head"><h2>最新拆解</h2><a class="more" href="/daily">全部 {stats['episodes']} 期 →</a></div>
  <div class="daily-list">{latest}</div>
</section>

<section class="callout">
  <h2>先把话说清楚：这里不承诺评级</h2>
  <p>本站只做学习与方法拆解。评级引用公开接口返回的结果，标注机构与日期；不同机构口径不同，字母不可横向比较；没有公开评级不等于评级差。任何公司分析都不构成投资建议或合规意见。</p>
</section>
"""
    canonical = f"{base}/learn"
    jsonld = [
        {
            "@context": "https://schema.org",
            "@type": "CollectionPage",
            "name": "ESG 学习中心",
            "description": "五条 ESG 学习路径：核心知识、沟通与英语、工具、作品集、证书。",
            "url": canonical,
            "inLanguage": "zh-Hans",
            "hasPart": [
                {"@type": "Article", "name": p["title"], "url": f"{base}/learn/{p['slug']}"}
                for p in paths
            ],
        },
        {
            "@context": "https://schema.org",
            "@type": "WebSite",
            "name": SITE_NAME,
            "url": base,
            "inLanguage": "zh-Hans",
            "description": SITE_TAGLINE,
        },
    ]
    return layout(
        title=f"ESG 学习中心｜五条路径学会读港股 ESG 报告 · {SITE_NAME}",
        description="面向零背景转行者与 ESG 咨询新人的学习路径：GRI、范围一/二/三碳核算、CDP、MSCI 评级、沟通英语、Excel/Python/Power BI、报告拆解作品集与证书选择。",
        canonical=canonical,
        body=body,
        base=base,
        active="learn",
        jsonld=jsonld,
    )


def render_learn_detail(path: dict, base: str) -> str:
    slug = path["slug"]
    canonical = f"{base}/learn/{slug}"
    modules = "".join(
        f"""<section class="module" id="m{i}">
  <div class="module-head"><span class="module-no">{i:02d}</span><h2>{esc(m['name'])}</h2></div>
  <p class="module-why">{esc(m['why'])}</p>
  <div class="module-grid">
    <div>
      <h3>学什么</h3>
      <ul class="check-list">{''.join(f'<li>{esc(x)}</li>' for x in m['learn'])}</ul>
    </div>
    <div>
      <h3>动手做</h3>
      <p class="practice">{esc(m['practice'])}</p>
      <h3>免费资源</h3>
      <ul class="resource-list">{''.join(f'<li>{_ext_link(r["url"], r["title"])}<span>{esc(r.get("note", ""))}</span></li>' for r in m.get('resources', []))}</ul>
    </div>
  </div>
  <div class="pitfall"><strong>常见误区</strong><ul>{''.join(f'<li>{esc(x)}</li>' for x in m.get('pitfalls', []))}</ul></div>
</section>"""
        for i, m in enumerate(path["modules"], start=1)
    )
    outcomes = "".join(f"<li>{esc(x)}</li>" for x in path["outcomes"])
    weeks = "".join(
        f"<tr><td>{esc(w['week'])}</td><td>{esc(w['focus'])}</td><td>{esc(w['deliverable'])}</td></tr>"
        for w in path.get("week_plan", [])
    )
    checklist = "".join(f"<li>{esc(x)}</li>" for x in path.get("checklist", []))
    related = content.episodes_for_codes(path.get("related_daily_codes", []))
    related_html = "".join(_episode_row(e) for e in related) or '<p class="muted">暂无关联拆解。</p>'
    crumb_items = [("首页", "/learn"), ("学习中心", "/learn"), (path["title"], f"/learn/{slug}")]
    crumb, crumb_data = _breadcrumb(crumb_items)
    crumb_data["itemListElement"] = [
        {"@type": "ListItem", "position": i + 1, "name": label, "item": f"{base}{url}" if url.startswith("/") else url}
        for i, (label, url) in enumerate(crumb_items)
    ]
    body = f"""
{crumb}
<article class="article">
  <header class="article-head">
    <p class="kicker">学习路径 0{esc(path['order'])}</p>
    <h1>{esc(path['title'])}</h1>
    <p class="lead">{esc(path['subtitle'])}</p>
    <div class="meta-row">
      <span>适合：{esc(path['audience'])}</span>
      <span>周期：{esc(path['duration'])}</span>
    </div>
  </header>

  <div class="summary-box">
    <h2>这条路径解决什么</h2>
    <p>{esc(path['goal'])}</p>
    <ul class="outcome-list">{outcomes}</ul>
  </div>

  {f'<section class="section"><div class="section-head"><h2>四周节奏</h2></div><table class="data-table"><thead><tr><th>时间</th><th>重点</th><th>产出</th></tr></thead><tbody>{weeks}</tbody></table></section>' if weeks else ''}

  <div class="module-list">{modules}</div>

  <section class="callout">
    <h2>完成标准</h2>
    <ul class="check-list">{checklist}</ul>
  </section>

  <section class="section">
    <div class="section-head"><h2>用真实报告练习</h2><a class="more" href="/daily">全部拆解 →</a></div>
    <div class="daily-list">{related_html}</div>
  </section>
</article>
"""
    jsonld = [
        {
            "@context": "https://schema.org",
            "@type": "Article",
            "headline": path["title"],
            "description": path["subtitle"],
            "inLanguage": "zh-Hans",
            "author": {"@type": "Organization", "name": SITE_NAME},
            "publisher": {"@type": "Organization", "name": SITE_NAME},
            "mainEntityOfPage": {"@type": "WebPage", "@id": canonical},
            "about": "ESG 学习与职业转行",
            "educationalLevel": "入门到进阶",
            "teaches": path["outcomes"],
        },
        {"@context": "https://schema.org", **crumb_data},
    ]
    return layout(
        title=f"{path['title']}｜ESG 学习路径 · {SITE_NAME}",
        description=_short(path["goal"], 150),
        canonical=canonical,
        body=body,
        base=base,
        active="learn",
        jsonld=jsonld,
        og_type="article",
    )


def _social_section(ep: dict, base: str) -> str:
    url = f"{base}/daily/{ep['slug']}"
    cards = []
    for post in distribution.build_posts(ep, url):
        target = f"copy-{ep['slug']}-{post['key']}"
        cards.append(
            f"""<div class="post-card">
  <div class="post-head">
    <div><strong>{esc(post['label'])}</strong><span>{esc(post['hint'])}</span></div>
    <button type="button" class="copy-btn" data-copy="{esc(target)}">复制</button>
  </div>
  <pre class="post-text" id="{esc(target)}">{esc(post['text'])}</pre>
</div>"""
        )
    return f"""
<section class="section distribution">
  <div class="section-head"><h3>内容分发文案</h3><p>已按平台分好，点「复制」即可直接发布；发布前可按需删改。</p></div>
  <div class="post-grid">{''.join(cards)}</div>
</section>
"""


def _daily_article_body(ep: dict, base: str, heading: str = "h2") -> str:
    meta = ep["rating_meta"]
    report = ep["report"]
    map_rows = "".join(
        f"<tr><td><strong>{esc(r['section'])}</strong></td><td>{esc(r['locator'])}</td>"
        f"<td>{esc(r['look_for'])}</td><td><code>{esc(r['clause'])}</code></td></tr>"
        for r in ep["reading_map"]
    )
    observations = "".join(f"<li>{esc(x)}</li>" for x in ep["observations"])
    rating_rows = "".join(
        f"""<tr class="{'is-stale' if r['stale'] else ''}">
  <td><strong>{esc(r['agency'])}</strong></td>
  <td><span class="rating-value">{esc(r['rating'])}</span></td>
  <td>{esc(r['rating_date'] or '—')}</td>
  <td>{esc(r['environmental'] or '—')}</td>
  <td>{esc(r['social'] or '—')}</td>
  <td>{esc(r['governance'] or '—')}</td>
  <td>{'时效提示' if r['stale'] else ''}</td>
</tr>"""
        for r in ep["ratings"]
    )
    rating_block = (
        f"""<div class="table-scroll"><table class="data-table rating-table">
      <thead><tr><th>机构</th><th>结果</th><th>日期</th><th>环境</th><th>社会</th><th>治理</th><th>备注</th></tr></thead>
      <tbody>{rating_rows}</tbody>
    </table></div>"""
        if ep["ratings"]
        else '<p class="muted">本期公开接口未返回评级结果；没有公开评级不等于评级差，也不补值。</p>'
    )
    question_items = []
    for item in ep["questions"]:
        if isinstance(item, dict):
            answer = esc(item.get("a") or "")
            answer_html = (
                f'<div class="q-answer"><span class="q-label">参考答法</span>{answer}</div>'
                if answer
                else ""
            )
            question_items.append(f'<li><p class="q-text">{esc(item.get("q") or "")}</p>{answer_html}</li>')
        else:
            question_items.append(f'<li><p class="q-text">{esc(item)}</p></li>')
    questions = "".join(question_items)
    has_answers = any(isinstance(x, dict) and x.get("a") for x in ep["questions"])
    has_practice = any(s.get("example") or s.get("practice") for s in ep["skills"])
    question_heading = "三个咨询师问题（附参考答法）" if has_answers else "三个咨询师问题"
    skill_heading = "可复用技能（含练习）" if has_practice else "可复用技能"

    skill_items = []
    for skill in ep["skills"]:
        blocks = [f"<strong>{esc(skill['name'])}</strong>"]
        blocks.append(f'<span class="skill-line"><b>怎么做</b>{esc(skill["how"])}</span>')
        if skill.get("example"):
            blocks.append(f'<span class="skill-line"><b>本期示例</b>{esc(skill["example"])}</span>')
        if skill.get("practice"):
            blocks.append(f'<span class="skill-line"><b>怎么练</b>{esc(skill["practice"])}</span>')
        skill_items.append(f"<li>{''.join(blocks)}</li>")
    skills = "".join(skill_items)
    return f"""
  <header class="article-head">
    <p class="kicker">{esc(ep['date'])} · {esc(ep['industry'])} · 第 {esc(ep.get('issue', ''))} 期</p>
    <{heading}>{esc(ep['company'])}｜{esc(ep['angle'])}</{heading}>
    <div class="meta-row">
      <span>公司代号 {esc(ep['code'])}</span>
      <span>报告：{_ext_link(report['url'], _short(report['title'], 64))}</span>
      <span>发布：{esc(report['release_date'])}</span>
    </div>
  </header>

  <div class="summary-box hook"><p>{esc(ep['hook'])}</p></div>

  <section class="section">
    <h3>为什么读这一份</h3>
    <p>{esc(ep['why'])}</p>
  </section>

  <section class="section">
    <div class="section-head"><h3>报告阅读地图</h3><p>页码为 PDF 页码，按报告书签或目录核对。</p></div>
    <div class="table-scroll"><table class="data-table map-table">
      <thead><tr><th>章节</th><th>位置</th><th>看什么</th><th>对应条款</th></tr></thead>
      <tbody>{map_rows}</tbody>
    </table></div>
  </section>

  <section class="section">
    <h3>本期观察</h3>
    <ul class="observation-list">{observations}</ul>
  </section>

  <section class="section rating-section">
    <div class="section-head"><h3>公开评级快照</h3><p>抓取于 {esc(meta['fetched_at'])} · 来源：{esc(meta['source'])}</p></div>
    {rating_block}
    <p class="table-note">{esc(meta['note'])} 环境／社会／治理分项仅部分机构提供，未提供者以「—」表示，不补值。</p>
    <div class="rating-read"><h3>怎么看这组评级</h3><p>{esc(ep['rating_read'])}</p></div>
  </section>

  <section class="section">
    <h3>{question_heading}</h3>
    <ol class="question-list">{questions}</ol>
  </section>

  <section class="section">
    <h3>{skill_heading}</h3>
    <ul class="skill-list">{skills}</ul>
  </section>

  <section class="callout takeaway"><h3>带走一句话</h3><p>{esc(ep['takeaway'])}</p></section>

  {_social_section(ep, base)}
"""


def _episode_seo(ep: dict) -> tuple[str, str]:
    """单期标题与描述：优先用内容文件里的 seo 字段，缺省时按模板兜底。"""
    seo = ep.get("seo") or {}
    company = ep["company"]
    code = ep["code"]
    report_title = (ep.get("report") or {}).get("title") or "ESG 报告"
    msci = (ep.get("rating_meta") or {}).get("msci")
    rating = f"MSCI {msci['rating']}（{msci['date']}）" if msci else "公开评级快照"
    title = seo.get("title") or f"{company}（{code}）ESG 报告拆解：{ep['angle']}"
    description = seo.get("description") or (
        f"{company}（{code}）《{report_title}》拆解：报告阅读地图、章节页码与{rating}，"
        f"说明不同机构评级口径的差异。"
    )
    return title, _short(description, 158)


_COPY_SCRIPT = """
<script>
document.addEventListener("click", async function (event) {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const node = document.getElementById(button.getAttribute("data-copy"));
  if (!node) return;
  const text = node.textContent;
  button.textContent = "已复制";
  setTimeout(function () { button.textContent = "复制"; }, 8000);
  try {
    await navigator.clipboard.writeText(text);
  } catch (error) {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
});
</script>
"""


def render_daily_detail(ep: dict, base: str) -> str:
    """单期独立页：正文、阅读地图、评级表与分发文案都在这一页。"""
    canonical = f"{base}/daily/{ep['slug']}"
    title, description = _episode_seo(ep)
    crumb, crumb_ld = _breadcrumb(
        [
            ("报告拆解", "/daily"),
            (f"{ep['company']}（{ep['code']}）", canonical),
        ]
    )
    pager = []
    prev_ep = content.daily_episode(ep["prev"]) if ep.get("prev") else None
    next_ep = content.daily_episode(ep["next"]) if ep.get("next") else None
    if prev_ep:
        pager.append(
            f'<a class="btn ghost" href="/daily/{esc(prev_ep["slug"])}">'
            f'← 第 {esc(prev_ep.get("issue", ""))} 期 · {esc(prev_ep["company"])}</a>'
        )
    if next_ep:
        pager.append(
            f'<a class="btn ghost" href="/daily/{esc(next_ep["slug"])}">'
            f'第 {esc(next_ep.get("issue", ""))} 期 · {esc(next_ep["company"])} →</a>'
        )
    pager.append('<a class="btn primary" href="/daily">全部拆解</a>')

    body = f"""{crumb}
<article class="episode-page">
{_daily_article_body(ep, base, heading="h1")}
</article>
<nav class="section" aria-label="期次导航"><div class="hero-actions">{''.join(pager)}</div></nav>
{_COPY_SCRIPT}
"""
    published = f"{ep['date']}T09:00:00+08:00"
    jsonld = [
        {
            "@context": "https://schema.org",
            "@type": "Article",
            "headline": title,
            "description": description,
            "datePublished": published,
            "dateModified": published,
            "inLanguage": "zh-Hans",
            "mainEntityOfPage": canonical,
            "about": {
                "@type": "Corporation",
                "name": ep["company"],
                "tickerSymbol": ep["code"],
            },
            "author": {"@type": "Organization", "name": SITE_NAME},
            "publisher": {"@type": "Organization", "name": SITE_NAME, "url": base},
            "isPartOf": {
                "@type": "CollectionPage",
                "name": "上市公司 ESG 报告拆解",
                "url": f"{base}/daily",
            },
        },
        {"@context": "https://schema.org", **crumb_ld},
    ]
    return layout(
        title=title,
        description=description,
        canonical=canonical,
        body=body,
        base=base,
        active="daily",
        jsonld=jsonld,
        og_type="article",
        published=published,
    )


def render_daily_index(base: str) -> str:
    series = content.series()
    episodes = content.daily_episodes()
    stats = content.site_stats()
    method = "".join(f"<li>{esc(x)}</li>" for x in series.get("method", []))

    rows = "".join(_episode_row(e) for e in episodes)
    slugs_js = json.dumps([e["slug"] for e in episodes], ensure_ascii=False)

    canonical = f"{base}/daily"
    body = f"""
<section class="hero compact">
  <p class="kicker">持续更新 · 每日一期 · 拆解 + 分发文案</p>
  <h1>上市公司 ESG 报告拆解</h1>
  <p class="lead">{esc(series['intro'])}</p>
  <dl class="hero-stats">
    <div><dt>{stats['episodes']}</dt><dd>期已发布</dd></div>
    <div><dt>{stats['industries']}</dt><dd>个行业</dd></div>
    <div><dt>{stats['agencies']}</dt><dd>家评级机构</dd></div>
    <div><dt>{stats['latest']}</dt><dd>最近更新</dd></div>
  </dl>
</section>

<details class="method-block">
  <summary>这套拆解怎么做（阅读方法）</summary>
  <ol class="steps method">{method}</ol>
</details>

<section class="section">
  <div class="section-head">
    <h2>全部拆解（{stats['episodes']} 期）</h2>
    <p>每期独立成页，包含报告阅读地图、评级快照与可直接复制的分发文案。</p>
    <a class="more" href="/daily/feed.xml">RSS 订阅 →</a>
  </div>
  <div class="daily-list">{rows or '<p class="muted">内容尚未生成，请先运行 python -m v2.scripts.daily_update。</p>'}</div>
</section>

<section class="callout">
  <h2>数据与口径</h2>
  <p>{esc(series.get('disclaimer', ''))}</p>
</section>

<script>
// 旧链接形如 /daily#2026-11-26-01211：这类锚点服务器收不到，只能在浏览器侧
// 转到对应的独立页面，避免旧分享链接变成死链。
(function () {{
  var slug = location.hash ? decodeURIComponent(location.hash.slice(1)) : "";
  if (!slug) return;
  var known = {slugs_js};
  if (known.indexOf(slug) !== -1) {{
    location.replace("/daily/" + encodeURIComponent(slug));
  }}
}})();
</script>
"""
    jsonld = [
        {
            "@context": "https://schema.org",
            "@type": "CollectionPage",
            "name": "上市公司 ESG 报告拆解",
            "description": _short(series["intro"], 200),
            "url": canonical,
            "inLanguage": "zh-Hans",
            "mainEntity": {
                "@type": "ItemList",
                "numberOfItems": len(episodes),
                "itemListElement": [
                    {
                        "@type": "ListItem",
                        "position": i + 1,
                        "url": f"{base}/daily/{e['slug']}",
                        "name": f"{e['company']}：{e['angle']}",
                    }
                    for i, e in enumerate(episodes)
                ],
            },
        }
    ]
    return layout(
        title=f"上市公司 ESG 报告拆解｜港股 ESG 报告与公开评级 · {SITE_NAME}",
        description=(
            "每日拆解一家港股上市公司的 ESG 报告与公开评级：报告结构、章节页码、评级快照，"
            "并附小红书/微博/朋友圈/LinkedIn 可直接复制的分发文案。"
        ),
        canonical=canonical,
        body=body,
        base=base,
        active="daily",
        jsonld=jsonld,
    )


def render_not_found(base: str) -> str:
    body = """
<section class="hero compact">
  <p class="kicker">404</p>
  <h1>这一页没有内容</h1>
  <p class="lead">可能是链接过期，或这一期还未发布。</p>
  <div class="hero-actions">
    <a class="btn primary" href="/daily">去报告拆解</a>
    <a class="btn ghost" href="/learn">去学习中心</a>
  </div>
</section>
"""
    return layout(
        title=f"页面不存在 · {SITE_NAME}",
        description="页面不存在，返回 ESG 智能报告系统首页。",
        canonical=f"{base}/learn",
        body=body,
        base=base,
        active="",
    )


def render_sitemap(base: str) -> str:
    latest = content.site_stats()["latest"] or date.today().isoformat()
    entries: list[tuple[str, str, str, str]] = [
        ("/", latest, "weekly", "1.0"),
        ("/learn", latest, "weekly", "0.9"),
        ("/daily", latest, "daily", "0.9"),
    ]
    for p in content.learn_paths():
        entries.append((f"/learn/{p['slug']}", latest, "monthly", "0.8"))
    # 每期拆解独立成页，各自进 sitemap；lastmod 用该期发布日期
    for ep in content.daily_episodes():
        entries.append((f"/daily/{ep['slug']}", ep["date"], "monthly", "0.7"))
    urls = "\n".join(
        f"  <url><loc>{xml_escape(base + path)}</loc><lastmod>{lastmod}</lastmod>"
        f"<changefreq>{freq}</changefreq><priority>{priority}</priority></url>"
        for path, lastmod, freq, priority in entries
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{urls}\n</urlset>\n"
    )


def render_robots(base: str) -> str:
    return (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n"
        "Disallow: /ui/index.html\n"
        f"Sitemap: {base}/sitemap.xml\n"
    )


def render_feed(base: str) -> str:
    series = content.series()
    episodes = content.daily_episodes()
    items = []
    for ep in episodes:
        try:
            dt = datetime.combine(date.fromisoformat(ep["date"]), time(9, 0), tzinfo=timezone.utc)
            pub = dt.strftime("%a, %d %b %Y %H:%M:%S +0000")
        except ValueError:
            pub = ""
        link = f"{base}/daily/{ep['slug']}"
        items.append(
            f"""    <item>
      <title>{xml_escape(ep['company'] + '：' + ep['angle'])}</title>
      <link>{xml_escape(link)}</link>
      <guid isPermaLink="true">{xml_escape(link)}</guid>
      <pubDate>{pub}</pubDate>
      <category>{xml_escape(ep['industry'])}</category>
      <description>{xml_escape(_short(ep['hook'], 220))}</description>
    </item>"""
        )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>{xml_escape('上市公司 ESG 报告拆解 · ' + SITE_NAME)}</title>
    <link>{xml_escape(base + '/daily')}</link>
    <description>{xml_escape(series['intro'])}</description>
    <language>zh-CN</language>
    <lastBuildDate>{datetime.now(timezone.utc).strftime('%a, %d %b %Y %H:%M:%S +0000')}</lastBuildDate>
{chr(10).join(items)}
  </channel>
</rss>
"""
