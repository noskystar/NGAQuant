"""BoardReport 渲染器：生成适合飞书/终端阅读的 Markdown 与单文件 HTML 日报。

设计约束：
    * 只消费 ``src.contracts.BoardReport``，不重新计算任何指标。
    * 空报告、缺字段、``generated_at`` 为 ``None`` 时都能安全渲染。
    * HTML 为单文件（内联 CSS、无外部 JS / 字体），所有动态文本都经过
      :func:`html.escape`，可直接作为附件发送。
"""
from __future__ import annotations

import html
import re
from datetime import datetime
from pathlib import Path
from typing import Any, List

from src.contracts import (
    SENTIMENT_LABELS,
    BoardReport,
    MarketSummary,
    SignalItem,
    StockEvidence,
    StockStat,
    label_cn,
)

# 信号类型 -> 中文展示名
SIGNAL_TYPE_CN = {
    "consensus_bullish": "多头共识",
    "consensus_bearish": "空头共识",
    "divergence": "多空分歧",
    "crowded": "拥挤过热",
    "contrarian": "逆向机会",
    "emerging": "热度新晋",
}

ACTION_ORDER = ["关注", "观察", "规避", "反向警惕"]

ACTION_COLORS = {
    "关注": "#d64545",
    "观察": "#2f7ed8",
    "规避": "#2f9e8f",
    "反向警惕": "#d97706",
}

SIGNAL_COLORS = {
    "strong_bullish": "#d64545",
    "bullish": "#ef8a8a",
    "neutral": "#9aa3af",
    "bearish": "#7fb4e8",
    "strong_bearish": "#2f7ed8",
}

DISCLAIMER = (
    "本报告仅对 NGA 公开论坛文本做统计与规则化归纳，不构成任何投资建议。"
    "样本量有限、发言者身份不可验证，请独立判断并自行承担风险。"
)

DATA_NOTES = [
    "情绪分数区间为 -1.0（极度看空）~ +1.0（极度看多），由财经词典引擎打分，可选 LLM 增强。",
    "板块情绪指数 = 100 × (0.6 × 加权平均情绪归一 + 0.4 × 看涨占比)，范围 0~100。",
    "个股热度 = 100 × (0.45×帖数 + 0.30×作者数 + 0.15×主题帖数 + 0.10×主楼数) 的归一加权；"
    "综合分 = 0.5×热度 + 0.5×情绪归一。",
    "趋势为相对上一份快照的热度变化，按百分比展示；首次分析无历史快照时趋势为 0。",
    "证据引用格式为 `tid#floor 作者：摘要`，tid 为帖子 ID，floor 为楼层号。",
    "仅统计成功抓取且可解析的公开楼层，删除、审核或登录可见内容不计入。",
]


# ============================================================
# 基础格式化工具
# ============================================================
def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _fmt_score(value: Any) -> str:
    """分数统一保留 1 位小数。"""
    return f"{_as_float(value):.1f}"


def _fmt_pct(value: Any) -> str:
    """0~1 的比例统一显示为 1 位小数百分数。"""
    return f"{_as_float(value) * 100:.1f}%"


def _fmt_sent(value: Any) -> str:
    """情绪分数统一保留 2 位小数，并带正负号。"""
    return f"{_as_float(value):+.2f}"


def _fmt_trend(value: Any) -> str:
    """趋势是 -1~1 的相对热度变化，按带符号百分数展示。"""
    return f"{_as_float(value) * 100:+.1f}%"


def _fmt_time(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value) if value else "—"


def _truncate(text: Any, limit: int = 80) -> str:
    raw = " ".join(str(text or "").split())
    if len(raw) <= limit:
        return raw
    return raw[: limit - 1] + "…"


def _md(text: Any) -> str:
    """转义 Markdown 表格单元格中的竖线并压平换行。"""
    return _truncate(text, 400).replace("|", "\\|")


def _summary(report: BoardReport) -> MarketSummary:
    summary = getattr(report, "summary", None)
    return summary if isinstance(summary, MarketSummary) else MarketSummary()


def _stocks(report: BoardReport) -> List[StockStat]:
    return list(getattr(report, "stocks", None) or [])


def _signals(report: BoardReport) -> List[SignalItem]:
    return list(getattr(report, "signals", None) or [])


def _generated_at(report: BoardReport) -> datetime:
    value = getattr(report, "generated_at", None)
    if isinstance(value, datetime):
        return value
    return datetime.now()


def _signal_type_cn(signal_type: Any) -> str:
    key = str(signal_type or "")
    return SIGNAL_TYPE_CN.get(key, key or "其他")


def _action(signal: SignalItem) -> str:
    action = str(getattr(signal, "action", "") or "观察")
    return action if action in ACTION_ORDER else action or "观察"


def _ratio(stock: StockStat) -> str:
    bull = _as_int(getattr(stock, "bullish_posts", 0))
    bear = _as_int(getattr(stock, "bearish_posts", 0))
    if bull == 0 and bear == 0:
        return "—"
    if bear == 0:
        return "∞"
    return f"{bull / bear:.1f}"


def _clean_evidence(text: Any) -> str:
    """去掉 NGA 引用前缀等噪音，兼容旧快照里已存下的脏文本。"""
    cleaned = str(text or "")
    cleaned = re.sub(r"(?i)Reply to Post by\s*\([^)]*\)", " ", cleaned)
    cleaned = re.sub(r"(?i)Reply to Post by[^\n]*", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _evidence_text(item: Any) -> str:
    """把 StockEvidence 或字符串证据统一成 `tid#floor 作者：摘要`。"""
    if isinstance(item, StockEvidence) or hasattr(item, "excerpt"):
        tid = str(getattr(item, "tid", "") or "")
        floor = _as_int(getattr(item, "floor", 0))
        author = str(getattr(item, "author", "") or "匿名")
        excerpt = _truncate(_clean_evidence(getattr(item, "excerpt", "")), 70)
        location = f"{tid}#{floor}" if tid else f"#{floor}"
        return f"{location} {author}：{excerpt}"
    return _truncate(_clean_evidence(item), 100)


def _sorted_signals(report: BoardReport, top_signals: int) -> List[SignalItem]:
    ranked = sorted(
        _signals(report),
        key=lambda s: (_as_float(getattr(s, "score", 0)), _as_float(getattr(s, "confidence", 0))),
        reverse=True,
    )
    return ranked[: max(0, top_signals)]


def _sorted_stocks(report: BoardReport, top_stocks: int) -> List[StockStat]:
    ranked = sorted(
        _stocks(report),
        key=lambda s: (_as_float(getattr(s, "score", 0)), _as_float(getattr(s, "heat", 0))),
        reverse=True,
    )
    return ranked[: max(0, top_stocks)]


def _divergence_stocks(report: BoardReport, limit: int = 3) -> List[StockStat]:
    conflicts = []
    for stock in _stocks(report):
        bull = _as_int(getattr(stock, "bullish_posts", 0))
        bear = _as_int(getattr(stock, "bearish_posts", 0))
        total = bull + bear
        if total >= 3 and min(bull, bear) / total >= 0.3:
            conflicts.append((min(bull, bear), stock))
    conflicts.sort(key=lambda pair: pair[0], reverse=True)
    return [stock for _, stock in conflicts[:limit]]


def _divergence_lines(report: BoardReport) -> List[str]:
    summary = _summary(report)
    dispersion = _as_float(summary.dispersion)
    lines: List[str] = []
    if dispersion >= 0.5:
        mood = "多空明显对立，任何单一方向的信号都需要更低置信度看待。"
    elif dispersion >= 0.3:
        mood = "存在一定分歧，建议结合个股结构而不是板块整体下结论。"
    else:
        mood = "整体共识度较高；一致性过强时反而要警惕拥挤反转风险。"
    lines.append(f"- 板块分歧度 **{dispersion:.2f}**（0 = 完全一致，1 = 极度分裂）：{mood}")

    conflicts = _divergence_stocks(report)
    if conflicts:
        lines.append("- 高分歧个股：")
        for stock in conflicts:
            lines.append(
                f"  - {getattr(stock, 'name', '—')}（{getattr(stock, 'code', '—')}）："
                f"看涨 {_as_int(getattr(stock, 'bullish_posts', 0))} 帖 / "
                f"看跌 {_as_int(getattr(stock, 'bearish_posts', 0))} 帖，"
                f"净情绪 {_fmt_sent(getattr(stock, 'sentiment', 0))}"
            )
    else:
        lines.append("- 暂无明显多空对峙的个股（看涨/看跌帖数需同时达到 3 帖以上才计入）。")
    return lines


# ============================================================
# Markdown
# ============================================================
def _md_header(report: BoardReport) -> List[str]:
    summary = _summary(report)
    stid = str(getattr(report, "stid", "") or "未知板块")
    board_name = str(getattr(report, "meta", {}).get("board_name", "") or "").strip()
    board = f"{board_name}（{stid}）" if board_name else stid
    lines = [
        "# NGAQuant 板块情绪日报",
        "",
        f"> 板块：**{board}** ・ 生成时间：{_fmt_time(getattr(report, 'generated_at', None))} ・ "
        f"样本：{_as_int(summary.analyzed_posts)} 帖 / {_as_int(summary.total_threads)} 主题帖 / "
        f"{_as_int(summary.unique_authors)} 位作者",
        "",
    ]
    return lines


def _md_overview(report: BoardReport) -> List[str]:
    summary = _summary(report)
    lines = [
        "## 一、情绪概览",
        "",
        "| 指标 | 数值 |",
        "| --- | --- |",
        f"| 情绪指数 | **{_fmt_score(summary.emotion_index)} / 100** |",
        f"| 贪恐标签 | {summary.greed_fear or '中性'} |",
        f"| 看涨 / 看跌 / 中性 | {_fmt_pct(summary.bullish_ratio)} / "
        f"{_fmt_pct(summary.bearish_ratio)} / {_fmt_pct(summary.neutral_ratio)} |",
        f"| 平均情绪 | {_fmt_sent(summary.avg_sentiment)} |",
        f"| 分歧度 | {_as_float(summary.dispersion):.2f} |",
        f"| 帖子样本 | 抓取 {_as_int(summary.total_posts)} 帖，分析 {_as_int(summary.analyzed_posts)} 帖 |",
    ]
    distribution = getattr(summary, "sentiment_distribution", None) or {}
    counts = [_as_int(distribution.get(label, 0)) for label in SENTIMENT_LABELS]
    if any(counts):
        parts = [f"{label_cn(label)} {count}" for label, count in zip(SENTIMENT_LABELS, counts)]
        lines.append(f"| 五档分布 | {' ・ '.join(parts)} |")
    lines.append("")
    notes = [str(n) for n in (getattr(summary, "notes", None) or []) if str(n).strip()]
    if notes:
        lines.append("> 备注：" + "；".join(notes))
        lines.append("")
    return lines


def _md_signals(report: BoardReport, top_signals: int) -> List[str]:
    signals = _sorted_signals(report, top_signals)
    lines = ["## 二、交易信号（按综合分降序）", ""]
    if not signals:
        lines.extend(["暂无数据（信号需要足够样本，可降低「最少提及帖数」后重试）。", ""])
        return lines
    lines.append("| 股票 | 动作 | 类型 | 综合分 | 置信度 | 理由 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for signal in signals:
        name = getattr(signal, "stock_name", "") or "—"
        code = getattr(signal, "stock_code", "") or "—"
        reason = _md(getattr(signal, "reason", "") or "—")
        lines.append(
            f"| {name}（{code}） | {_md(_action(signal))} | {_md(_signal_type_cn(getattr(signal, 'signal_type', '')))} "
            f"| {_fmt_score(signal.score)} | {_fmt_pct(signal.confidence)} | {reason} |"
        )
    lines.append("")

    with_evidence = [s for s in signals if list(getattr(s, "evidence", None) or [])]
    if with_evidence:
        lines.extend(["### 信号证据摘录", ""])
        for signal in with_evidence:
            title = f"{getattr(signal, 'stock_name', '—')}（{getattr(signal, 'stock_code', '—')}）"
            lines.append(f"**{title} ・ {_action(signal)}**")
            for item in list(getattr(signal, "evidence", None) or [])[:5]:
                lines.append(f"- {_evidence_text(item)}")
            lines.append("")
    return lines


def _md_stocks(report: BoardReport, top_stocks: int) -> List[str]:
    stocks = _sorted_stocks(report, top_stocks)
    lines = ["## 三、个股榜（按综合分排序）", ""]
    if not stocks:
        lines.extend(["暂无数据（当前样本未匹配到可统计的个股）。", ""])
        return lines
    lines.append("| # | 代码 | 名称 | 提及帖数 | 独立作者 | 多空比 | 净情绪 | 热度 | 综合分 | 趋势 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for index, stock in enumerate(stocks, start=1):
        lines.append(
            f"| {index} | {_md(getattr(stock, 'code', '—'))} | {_md(getattr(stock, 'name', '—'))} "
            f"| {_as_int(getattr(stock, 'post_count', 0))} | {_as_int(getattr(stock, 'unique_authors', 0))} "
            f"| {_ratio(stock)} | {_fmt_sent(getattr(stock, 'sentiment', 0))} "
            f"| {_fmt_score(getattr(stock, 'heat', 0))} | {_fmt_score(getattr(stock, 'score', 0))} "
            f"| {_fmt_trend(getattr(stock, 'trend', 0))} |"
        )
    lines.append("")

    evidence_stocks = [s for s in stocks[:3] if list(getattr(s, "evidence", None) or [])]
    if evidence_stocks:
        lines.extend(["### 个股证据摘录", ""])
        for stock in evidence_stocks:
            lines.append(f"**{getattr(stock, 'name', '—')}（{getattr(stock, 'code', '—')}）**")
            for item in list(getattr(stock, "evidence", None) or [])[:3]:
                lines.append(f"- {_evidence_text(item)}")
            lines.append("")
    return lines


def _md_footer(report: BoardReport) -> List[str]:
    summary = _summary(report)
    lines = ["## 四、分歧提示", ""]
    lines.extend(_divergence_lines(report))
    lines.extend(["", "## 五、数据口径", ""])
    lines.extend([f"- {note}" for note in DATA_NOTES])
    lines.extend(["", "## 六、免责声明", "", f"> {DISCLAIMER}", ""])
    if not summary.analyzed_posts:
        lines.extend(["> 提示：本次报告没有任何可用样本，以上结论仅供占位，请勿据此决策。", ""])
    return lines


def render_markdown(report: BoardReport, top_stocks: int = 20, top_signals: int = 10) -> str:
    """把 BoardReport 渲染成 Markdown 日报。

    Args:
        report: 聚合层产物。
        top_stocks: 个股榜最多展示条数。
        top_signals: 信号表最多展示条数。
    """
    lines: List[str] = []
    lines.extend(_md_header(report))
    lines.extend(_md_overview(report))
    lines.extend(_md_signals(report, top_signals))
    lines.extend(_md_stocks(report, top_stocks))
    lines.extend(_md_footer(report))
    return "\n".join(lines).rstrip() + "\n"


# ============================================================
# HTML
# ============================================================
CSS = """
:root{--bg:#f6f7f9;--card:#ffffff;--text:#1f2933;--muted:#6b7280;--line:#e5e7eb;
--red:#d64545;--blue:#2f7ed8;--green:#2f9e8f;--orange:#d97706}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);line-height:1.6;
font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:24px}
header h1{font-size:1.5rem;margin:0 0 6px}
.meta{color:var(--muted);font-size:.85rem}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:20px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px}
.kpi .k{color:var(--muted);font-size:.78rem}
.kpi .v{font-size:1.35rem;font-weight:700;margin-top:2px}
section{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin:18px 0}
h2{font-size:1.05rem;margin:0 0 12px}
h3{font-size:.92rem;margin:16px 0 8px;color:var(--muted)}
.table-scroll{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:.86rem}
th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}
th{color:var(--muted);font-weight:600;font-size:.78rem}
td.reason{white-space:normal;min-width:220px}
.bar-row{display:grid;grid-template-columns:minmax(120px,1.1fr) 3fr 60px;gap:10px;
align-items:center;margin:8px 0;font-size:.86rem}
.bar-label{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bar-track{background:#eef1f5;border-radius:999px;height:10px;overflow:hidden}
.bar-fill{height:100%;border-radius:999px;background:linear-gradient(90deg,#f0a868,#d64545)}
.bar-val{text-align:right;color:var(--muted);font-variant-numeric:tabular-nums}
.sig{border:1px solid var(--line);border-left-width:5px;border-radius:8px;padding:10px 14px;margin:10px 0}
.sig .head{display:flex;flex-wrap:wrap;gap:10px;align-items:baseline}
.sig .head strong{font-size:.95rem}
.badge{font-size:.75rem;padding:1px 8px;border-radius:999px;border:1px solid currentColor}
.sig p{margin:6px 0 0;font-size:.86rem}
.sig .label{color:var(--muted);font-size:.82rem}
.stack{display:flex;height:16px;border-radius:999px;overflow:hidden;margin-top:10px;background:#eef1f5}
.stack span{display:block;height:100%}
.legend{display:flex;flex-wrap:wrap;gap:12px;font-size:.78rem;color:var(--muted);margin-top:8px}
.legend i{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:4px}
.empty{color:var(--muted);text-align:center;padding:16px 0;margin:0}
ul{margin:6px 0 0;padding-left:20px;font-size:.86rem}
li{margin:3px 0}
footer{color:var(--muted);font-size:.78rem;margin:24px 0 8px}
@media(max-width:640px){.wrap{padding:14px}section{padding:14px}
.bar-row{grid-template-columns:96px 1fr 48px}.sig .head{gap:6px}}
"""


def _html_head(report: BoardReport) -> str:
    stid = html.escape(str(getattr(report, "stid", "") or "未知板块"))
    board_name = str(getattr(report, "meta", {}).get("board_name", "") or "").strip()
    title = f"NGAQuant 板块情绪日报 · {html.escape(board_name) or stid}"
    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{title}</title>\n<style>{CSS}</style>\n</head>\n<body>\n"
    )


def _html_header(report: BoardReport) -> str:
    summary = _summary(report)
    stid = html.escape(str(getattr(report, "stid", "") or "未知板块"))
    board_name = str(getattr(report, "meta", {}).get("board_name", "") or "").strip()
    board = f"{html.escape(board_name)}（{stid}）" if board_name else stid
    meta = (
        f"板块 {board} ・ 生成时间 {html.escape(_fmt_time(getattr(report, 'generated_at', None)))} ・ "
        f"样本 {_as_int(summary.analyzed_posts)} 帖 / {_as_int(summary.total_threads)} 主题帖 / "
        f"{_as_int(summary.unique_authors)} 位作者"
    )
    return (
        "<header><h1>NGAQuant 板块情绪日报</h1>"
        f'<div class="meta">{meta}</div></header>\n'
    )


def _html_kpis(report: BoardReport) -> str:
    summary = _summary(report)
    cards = [
        ("情绪指数", _fmt_score(summary.emotion_index)),
        ("贪恐标签", html.escape(str(summary.greed_fear or "中性"))),
        ("样本帖数", str(_as_int(summary.analyzed_posts))),
        ("独立作者", str(_as_int(summary.unique_authors))),
        ("看涨 / 看跌", f"{_fmt_pct(summary.bullish_ratio)} / {_fmt_pct(summary.bearish_ratio)}"),
        ("分歧度", f"{_as_float(summary.dispersion):.2f}"),
    ]
    cells = "".join(
        f'<div class="card kpi"><div class="k">{html.escape(name)}</div>'
        f'<div class="v">{value}</div></div>'
        for name, value in cards
    )
    return f'<div class="grid">{cells}</div>\n'


def _html_sentiment_stack(report: BoardReport) -> str:
    summary = _summary(report)
    distribution = getattr(summary, "sentiment_distribution", None) or {}
    counts = [_as_int(distribution.get(label, 0)) for label in SENTIMENT_LABELS]
    total = sum(counts)
    if total <= 0:
        return '<p class="empty">暂无数据（情感分布）</p>'
    segments = "".join(
        f'<span style="width:{count / total * 100:.1f}%;background:{SIGNAL_COLORS[label]}"></span>'
        for label, count in zip(SENTIMENT_LABELS, counts)
    )
    legend = "".join(
        f'<span><i style="background:{SIGNAL_COLORS[label]}"></i>{html.escape(label_cn(label))} {count}</span>'
        for label, count in zip(SENTIMENT_LABELS, counts)
    )
    return f'<div class="stack">{segments}</div><div class="legend">{legend}</div>'


def _html_signals(report: BoardReport) -> str:
    signals = _sorted_signals(report, 20)
    if not signals:
        return '<section><h2>交易信号</h2><p class="empty">暂无数据（信号需要足够样本）</p></section>\n'
    cards = []
    for signal in signals:
        action = _action(signal)
        color = ACTION_COLORS.get(action, "#6b7280")
        name = html.escape(str(getattr(signal, "stock_name", "") or "—"))
        code = html.escape(str(getattr(signal, "stock_code", "") or "—"))
        reasons = [
            f'<span class="label">综合分</span> <strong>{_fmt_score(signal.score)}</strong>',
            f'<span class="label">置信度</span> <strong>{_fmt_pct(signal.confidence)}</strong>',
            f'<span class="label">类型</span> {html.escape(_signal_type_cn(getattr(signal, "signal_type", "")))}',
        ]
        risk = str(getattr(signal, "risk", "") or "").strip()
        evidence = [e for e in (getattr(signal, "evidence", None) or []) if str(e).strip()]
        card = [
            f'<div class="sig" style="border-left-color:{color}">',
            '<div class="head">',
            f"<strong>{name}（{code}）</strong>",
            f'<span class="badge" style="color:{color}">{html.escape(action)}</span>',
            *reasons,
            "</div>",
            f'<p><span class="label">理由</span> {html.escape(str(getattr(signal, "reason", "") or "—"))}</p>',
        ]
        if risk:
            card.append(f'<p><span class="label">风险</span> {html.escape(risk)}</p>')
        if evidence:
            items = "".join(f"<li>{html.escape(_evidence_text(e))}</li>" for e in evidence[:5])
            card.append(f'<p class="label">证据</p><ul>{items}</ul>')
        card.append("</div>")
        cards.append("".join(card))
    return '<section><h2>交易信号（按综合分降序）</h2>' + "".join(cards) + "</section>\n"


def _html_stocks(report: BoardReport) -> str:
    stocks = _sorted_stocks(report, 20)
    if not stocks:
        return '<section><h2>个股榜（按综合分排序）</h2><p class="empty">暂无数据（未匹配到可统计个股）</p></section>\n'
    rows = []
    for index, stock in enumerate(stocks, start=1):
        name = html.escape(str(getattr(stock, "name", "—")))
        code = html.escape(str(getattr(stock, "code", "—")))
        rows.append(
            f'<div class="bar-row"><span class="bar-label">{index}. {name}（{code}）</span>'
            f'<div class="bar-track"><div class="bar-fill" style="width:{max(0.0, min(100.0, _as_float(getattr(stock, "heat", 0)))):.1f}%">'
            f'</div></div><span class="bar-val">{_fmt_score(getattr(stock, "heat", 0))}</span></div>'
        )
    table_rows = []
    for stock in stocks:
        table_rows.append(
            "<tr>"
            f'<td>{html.escape(str(getattr(stock, "code", "—")))}</td>'
            f'<td>{html.escape(str(getattr(stock, "name", "—")))}</td>'
            f'<td>{_as_int(getattr(stock, "post_count", 0))}</td>'
            f'<td>{_as_int(getattr(stock, "unique_authors", 0))}</td>'
            f'<td>{_ratio(stock)}</td>'
            f'<td>{_fmt_sent(getattr(stock, "sentiment", 0))}</td>'
            f'<td>{_fmt_score(getattr(stock, "heat", 0))}</td>'
            f'<td>{_fmt_score(getattr(stock, "score", 0))}</td>'
            f'<td>{_fmt_trend(getattr(stock, "trend", 0))}</td>'
            "</tr>"
        )
    table = (
        '<div class="table-scroll"><table><thead><tr>'
        "<th>代码</th><th>名称</th><th>提及帖数</th><th>独立作者</th>"
        "<th>多空比</th><th>净情绪</th><th>热度</th><th>综合分</th><th>趋势</th>"
        "</tr></thead><tbody>" + "".join(table_rows) + "</tbody></table></div>"
    )
    return (
        '<section><h2>个股榜（按综合分排序）</h2><h3>热度条形图</h3>'
        + "".join(rows)
        + "<h3>明细</h3>"
        + table
        + "</section>\n"
    )


def _html_divergence_item(line: str) -> str:
    text = line.strip()
    if text.startswith("- "):
        text = text[2:]
    return f"<li>{html.escape(text)}</li>"


def _html_footer(report: BoardReport) -> str:
    summary = _summary(report)
    divergence = "".join(_html_divergence_item(line) for line in _divergence_lines(report))
    notes = "".join(f"<li>{html.escape(note)}</li>" for note in DATA_NOTES)
    empty_hint = ""
    if not _as_int(summary.analyzed_posts):
        empty_hint = '<p class="empty">本次报告没有任何可用样本，请勿据此决策。</p>'
    return (
        '<section><h2>分歧提示</h2><ul>' + divergence + "</ul></section>\n"
        '<section><h2>数据口径</h2><ul>' + notes + "</ul></section>\n"
        '<footer><strong>免责声明</strong><br>' + html.escape(DISCLAIMER)
        + empty_hint + "</footer>\n"
    )


def render_html(report: BoardReport) -> str:
    """把 BoardReport 渲染成单文件 HTML（内联 CSS，无外部依赖）。"""
    return (
        _html_head(report)
        + '<div class="wrap">\n'
        + _html_header(report)
        + _html_kpis(report)
        + '<section><h2>情感分布</h2>' + _html_sentiment_stack(report) + "</section>\n"
        + _html_signals(report)
        + _html_stocks(report)
        + _html_footer(report)
        + "</div>\n</body>\n</html>\n"
    )


# ============================================================
# 落盘
# ============================================================
def _safe_stem(value: Any) -> str:
    raw = str(value or "unknown")
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in raw)
    return cleaned or "unknown"


def save_report(report: BoardReport, out_dir: str = "output") -> tuple[str, str]:
    """把报告写入 ``out_dir``，返回 ``(markdown_path, html_path)``。

    文件名格式：``report_{stid}_{YYYYmmdd_HHMMSS}.md/.html``，目录自动创建。
    时间戳优先取 ``report.generated_at``，缺失时使用当前时间。
    """
    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = _generated_at(report).strftime("%Y%m%d_%H%M%S")
    stem = f"report_{_safe_stem(getattr(report, 'stid', 'unknown'))}_{stamp}"
    md_path = directory / f"{stem}.md"
    html_path = directory / f"{stem}.html"
    md_path.write_text(render_markdown(report), encoding="utf-8")
    html_path.write_text(render_html(report), encoding="utf-8")
    return str(md_path), str(html_path)
