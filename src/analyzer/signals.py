"""NGAQuant v2 可执行信号生成。

规则严格对应 ``docs/ARCHITECTURE_V2.md`` 第 3.4 节：

================  ==================================================  ==========
signal_type       触发条件                                            action
================  ==================================================  ==========
consensus_bullish post_count>=min_posts, sentiment>=0.25,            关注
                  bullish_ratio>=0.55
consensus_bearish post_count>=min_posts, sentiment<=-0.25,           规避
                  bearish_ratio>=0.55
divergence        post_count>=5, 看多与看空占比都>=0.30               观察
crowded           heat>=70 且板块 emotion_index>=75                 反向警惕
contrarian        板块 emotion_index<=25 且个股 sentiment>=0.20      关注
emerging          trend>=0.25 且 post_count>=3                      关注
================  ==================================================  ==========

同一只股票可以同时触发多条信号（含义不同，因此分别保留），但每只股票最多
输出 2 条，总数受 ``top_n`` 限制。所有输出仅是基于论坛文本的统计结果，
不构成投资建议，也不出现「必涨/必跌/保证收益」式措辞。
"""
from __future__ import annotations

from collections import Counter

from src.contracts import BoardReport, SignalItem, StockStat

_MIN_POSTS_DEFAULT = 3
_TOP_N_DEFAULT = 15
_MAX_SIGNALS_PER_STOCK = 2

#: 不同信号类型的 action 映射。
_ACTIONS = {
    "consensus_bullish": "关注",
    "consensus_bearish": "规避",
    "divergence": "观察",
    "crowded": "反向警惕",
    "contrarian": "关注",
    "emerging": "关注",
}

#: 不同信号类型的评分微调，避免所有信号都挤在同一个分数段。
_SCORE_ADJUSTMENTS = {
    "consensus_bullish": 4.0,
    "consensus_bearish": 4.0,
    "divergence": -4.0,
    "crowded": -2.0,
    "contrarian": 2.0,
    "emerging": 3.0,
}

#: crowded / divergence 的信号不确定更高，置信度需要下调。
_CONFIDENCE_PENALTIES = {
    "divergence": 0.85,
    "crowded": 0.90,
}


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _ratios(stat: StockStat) -> tuple[float, float, float]:
    """返回 ``(看涨占比, 看跌占比, 中性占比)``；无帖子时全为 0。"""
    total = stat.bullish_posts + stat.bearish_posts + stat.neutral_posts
    if total <= 0:
        return 0.0, 0.0, 0.0
    return (
        stat.bullish_posts / total,
        stat.bearish_posts / total,
        stat.neutral_posts / total,
    )


def _majority_ratio(stat: StockStat) -> float:
    bullish, bearish, neutral = _ratios(stat)
    return max(bullish, bearish, neutral)


def _confidence(stat: StockStat, majority_ratio: float, signal_type: str) -> float:
    """综合样本量、方向一致性、情绪强度计算置信度，范围 0.05~0.95。"""
    sample_factor = min(1.0, max(0.0, stat.post_count) / 10.0)
    consistency = _clamp(majority_ratio, 0.0, 1.0)
    strength = 0.5 + 0.5 * min(1.0, abs(stat.sentiment))
    raw = 0.40 * sample_factor + 0.35 * consistency + 0.25 * strength
    raw *= _CONFIDENCE_PENALTIES.get(signal_type, 1.0)
    return round(_clamp(raw, 0.05, 0.95), 4)


def _score(stat: StockStat, signal_type: str) -> float:
    """0..100 的信号强度分，随情绪强度、样本量和信号类型微调。"""
    base = (
        50.0
        + 30.0 * min(1.0, abs(stat.sentiment))
        + 20.0 * min(1.0, max(0, stat.post_count) / 20.0)
    )
    base += _SCORE_ADJUSTMENTS.get(signal_type, 0.0)
    return round(_clamp(base, 0.0, 100.0), 2)


def _percent(ratio: float) -> str:
    return f"{ratio * 100:.0f}%"


def _reason(stat: StockStat, signal_type: str, emotion_index: float) -> str:
    """生成包含关键数字的中文触发理由。"""
    n = stat.post_count
    sentiment = stat.sentiment
    bullish, bearish, _ = _ratios(stat)
    heat = stat.heat

    if signal_type == "consensus_bullish":
        return (
            f"{n} 帖提及，看多占比 {_percent(bullish)}，"
            f"净情绪 {sentiment:+.2f}，热度 {heat:.1f}，看多共识较强。"
        )
    if signal_type == "consensus_bearish":
        return (
            f"{n} 帖提及，看空占比 {_percent(bearish)}，"
            f"净情绪 {sentiment:+.2f}，热度 {heat:.1f}，看空共识较强。"
        )
    if signal_type == "divergence":
        return (
            f"{n} 帖提及，看多占比 {_percent(bullish)}、看空占比 {_percent(bearish)}，"
            f"净情绪 {sentiment:+.2f}，多空分歧显著。"
        )
    if signal_type == "crowded":
        return (
            f"个股热度 {heat:.1f}/100，板块情绪指数 {emotion_index:.1f}，"
            "关注度与情绪同步处于高位。"
        )
    if signal_type == "contrarian":
        return (
            f"板块情绪指数仅 {emotion_index:.1f}，个股净情绪 {sentiment:+.2f}"
            f"（{n} 帖提及，看多占比 {_percent(bullish)}），与板块情绪出现背离。"
        )
    if signal_type == "emerging":
        return (
            f"热度较上一周期变化 {stat.trend:+.2f}，{n} 帖提及，"
            f"当前热度 {heat:.1f}，关注度快速抬升。"
        )
    return f"{n} 帖提及，净情绪 {sentiment:+.2f}，热度 {heat:.1f}。"


def _risk(stat: StockStat, signal_type: str) -> str:
    """生成主要风险提示；避免绝对化、保证收益类措辞。"""
    if signal_type == "consensus_bullish":
        if stat.post_count < 5:
            return (
                f"样本量偏小（仅 {stat.post_count} 帖），看多共识稳定性不足；"
                "热度回落或出现利空时，情绪容易反转。"
            )
        return "看多共识可能已被部分计价；若板块情绪转弱或出现利空，存在回调风险。"
    if signal_type == "consensus_bearish":
        if stat.post_count < 5:
            return (
                f"样本量偏小（仅 {stat.post_count} 帖），看空共识稳定性不足；"
                "超跌反弹或消息面变化时，结论可能反转。"
            )
        return (
            "看空共识集中时容易出现超跌反弹；消息面变化时，"
            "结论可能随情绪修复而反转。"
        )
    if signal_type == "divergence":
        return (
            "多空力量接近，方向不明，短期波动可能放大；"
            "样本不足时分歧会更高，信号可靠性下降。"
        )
    if signal_type == "crowded":
        return (
            "板块与个股同时过热，情绪透支后的回撤风险较高；"
            "该信号仅用于反向警惕，不构成交易建议。"
        )
    if signal_type == "contrarian":
        return (
            "逆势判断胜率不稳定，板块情绪可能继续恶化；"
            "个股基本面或消息面变化会使信号失效。"
        )
    if signal_type == "emerging":
        return (
            "热度上升可能由短期话题驱动，存在趋势反转风险；"
            "样本不足时不宜过度解读。"
        )
    return "样本量、情绪反转与流动性变化均可能使信号失效。"


def _evidence(stat: StockStat) -> list[str]:
    """取前 2 条证据摘要（report 中已按强度排序）。"""
    return [item.excerpt for item in stat.evidence[:2] if item.excerpt]


def _build_signal(
    stat: StockStat,
    signal_type: str,
    emotion_index: float,
) -> SignalItem:
    return SignalItem(
        stock_code=stat.code,
        stock_name=stat.name or stat.code,
        market=stat.market,
        action=_ACTIONS[signal_type],
        signal_type=signal_type,
        score=_score(stat, signal_type),
        confidence=_confidence(stat, _majority_ratio(stat), signal_type),
        reason=_reason(stat, signal_type, emotion_index),
        risk=_risk(stat, signal_type),
        mentions=stat.mentions,
        sentiment=stat.sentiment,
        heat=stat.heat,
        evidence=_evidence(stat),
    )


def _triggered_types(stat: StockStat, emotion_index: float, min_posts: int) -> list[str]:
    """返回单只股票命中的全部信号类型（按规则表顺序）。"""
    bullish, bearish, _ = _ratios(stat)
    triggered: list[str] = []

    if stat.post_count >= min_posts and stat.sentiment >= 0.25 and bullish >= 0.55:
        triggered.append("consensus_bullish")
    if stat.post_count >= min_posts and stat.sentiment <= -0.25 and bearish >= 0.55:
        triggered.append("consensus_bearish")
    if stat.post_count >= 5 and bullish >= 0.30 and bearish >= 0.30:
        triggered.append("divergence")
    if stat.heat >= 70 and emotion_index >= 75:
        triggered.append("crowded")
    if emotion_index <= 25 and stat.sentiment >= 0.20:
        triggered.append("contrarian")
    if stat.trend >= 0.25 and stat.post_count >= 3:
        triggered.append("emerging")

    return triggered


def generate_signals(
    report: BoardReport,
    min_posts: int = _MIN_POSTS_DEFAULT,
    top_n: int = _TOP_N_DEFAULT,
) -> list[SignalItem]:
    """从 ``BoardReport`` 生成可执行信号列表。

    Args:
        report: 聚合层输出的板块报告（只读，不会被修改）。
        min_posts: ``consensus_*`` 类信号要求的最小帖子数。
        top_n: 最多返回的信号条数；每只股票最多 2 条。

    Returns:
        按 ``(score, confidence)`` 降序的信号列表；空报告返回 ``[]``。
    """
    if report is None or not getattr(report, "stocks", None):
        return []

    top_n = int(top_n)
    if top_n <= 0:
        return []
    min_posts = max(0, int(min_posts))
    raw_emotion = getattr(report.summary, "emotion_index", 50.0)
    emotion_index = float(50.0 if raw_emotion is None else raw_emotion)

    candidates: list[SignalItem] = []
    for stat in report.stocks:
        for signal_type in _triggered_types(stat, emotion_index, min_posts):
            candidates.append(_build_signal(stat, signal_type, emotion_index))

    # 全局按强度排序；同分时用置信度、提及数和代码保证结果稳定。
    candidates.sort(
        key=lambda item: (
            -item.score,
            -item.confidence,
            -item.mentions,
            item.stock_code,
            item.signal_type,
        )
    )

    selected: list[SignalItem] = []
    per_stock: Counter[str] = Counter()
    for item in candidates:
        if per_stock[item.stock_code] >= _MAX_SIGNALS_PER_STOCK:
            continue
        selected.append(item)
        per_stock[item.stock_code] += 1
        if len(selected) >= top_n:
            break

    return selected
