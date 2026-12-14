"""NGAQuant v2 聚合引擎：帖子级分析 → 个股统计 + 板块情绪。

设计约定（与 ``docs/ARCHITECTURE_V2.md`` 第 3.4 节一致）：

* 帖子权重 ``w = max(confidence, 0.1) * thread_weight * (1.5 if 主楼 else 1.0)``。
  ``thread_weight`` 由主题回复数决定（1.0~1.5，见 ``pipeline.compute_thread_weights``），
  高楼层主题的发言在情绪统计中权重更高。
* 个股情绪 ``sentiment = Σ(w_i * score_i) / Σw_i``。
* ``sentiment_confidence = Σ(w_i * confidence_i) / Σw_i``。
* 关注度
  ``heat = 100 * (0.45*log1p(post)/log1p(max_post) + 0.30*authors/max_authors
  + 0.15*threads/max_threads + 0.10*main_posts/max_main)``，
  任一分母为 0 时该项计 0；全部为 0 时 ``heat = 0``。
* 综合分 ``score = 0.5*heat + 0.5*((sentiment+1)/2*100)``，保留 2 位小数。
* 趋势 ``trend = clip((heat - previous_heat[code]) / 100, -1, 1)``，
  没有历史快照时 ``trend = 0``。
* 板块情绪指数
  ``emotion_index = 100 * (0.6*((avg_sentiment+1)/2) + 0.4*看涨占比归一)``，
  其中「看涨占比归一」取 ``看涨占比 + 0.5*中性占比``（等价于
  ``(看涨占比 - 看跌占比 + 1) / 2``）。这样全中性时指数为 50，
  全看涨/全看跌时分别为 100/0，避免中性样本被打到 0 或 100。
* 分歧度 ``dispersion = min(1, 帖子情绪分总体标准差 * 2)``，样本 < 2 时为 0。
* 贪恐标签：``<20 极度恐惧 / <40 恐惧 / <60 中性 / <80 贪婪 / >=80 极度贪婪``。

本模块是纯离线内存计算：不读数据库、不写文件、不发起网络请求。
"""
from __future__ import annotations

import math
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable, Optional

from src.contracts import (
    BEARISH,
    BULLISH,
    NEUTRAL,
    SENTIMENT_LABELS,
    STRONG_BEARISH,
    STRONG_BULLISH,
    BoardReport,
    MarketSummary,
    PostAnalysis,
    StockEvidence,
    StockStat,
    ThreadInfo,
    label_from_score,
)

# ------------------------------------------------------------
# 常量
# ------------------------------------------------------------
_BULLISH_LABELS = frozenset({STRONG_BULLISH, BULLISH})
_BEARISH_LABELS = frozenset({STRONG_BEARISH, BEARISH})

_EVIDENCE_LIMIT = 3
_EXCERPT_LIMIT = 120

_HOT_KEYWORD_MIN_COUNT = 2
_HOT_KEYWORD_LIMIT = 10
_HOT_KEYWORD_MIN_CHARS = 20
#: 进入「被更长词包含」去重前的候选上限，避免大样本下 O(n^2) 去重过慢。
_HOT_KEYWORD_CANDIDATE_LIMIT = 500

#: 语气助词：候选词中只要出现就丢弃。
_PARTICLES = frozenset("的了吗呢吧啊呀哦嗯哈")

#: 人称/指示代词：出现在候选词首时丢弃（避免「我看」「这个」类碎片）。
_LEADING_STOP_CHARS = frozenset("我你他她它谁啥这那哪")

#: 多字停用词（常见口语/论坛套话）。
_STOP_WORDS = frozenset(
    {
        "今天", "明天", "昨天", "现在", "最近", "目前", "感觉", "觉得", "认为",
        "可能", "应该", "需要", "开始", "继续", "已经", "还是", "就是", "没有",
        "不是", "这种", "那种", "一个", "一些", "这个", "那个", "我们", "你们",
        "他们", "自己", "什么", "怎么", "为什么", "可以", "但是", "因为", "所以",
        "如果", "虽然", "然而", "不过", "其实", "然后", "而且", "并且", "或者",
        "以及", "看到", "说说", "一下", "大家", "各位", "帖子", "楼主", "回复",
        "引用", "直接", "真的", "有点", "比较", "非常", "时候", "东西",
    }
)

_CN_SEGMENT_RE = re.compile(r"[\u4e00-\u9fff]+")
_WHITESPACE_RE = re.compile(r"\s+")


# ------------------------------------------------------------
# 内部累加器
# ------------------------------------------------------------
@dataclass
class _StockAcc:
    """单只股票的中间聚合结果。"""

    code: str
    name: str = ""
    mentions: int = 0
    post_count: int = 0
    main_post_count: int = 0

    authors: set[str] = field(default_factory=set)
    thread_ids: set[str] = field(default_factory=set)
    thread_order: list[str] = field(default_factory=list)

    bullish_posts: int = 0
    bearish_posts: int = 0
    neutral_posts: int = 0

    sentiment_weight_sum: float = 0.0
    sentiment_value_sum: float = 0.0
    confidence_weight_sum: float = 0.0
    confidence_value_sum: float = 0.0

    first_seen_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None

    evidence: list[tuple[float, int, StockEvidence]] = field(default_factory=list)


# ------------------------------------------------------------
# 小工具
# ------------------------------------------------------------
def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _clean_text(text: str | None) -> str:
    """压缩空白，去掉首尾空格；``None`` 视为空串。"""
    if not text:
        return ""
    return _WHITESPACE_RE.sub(" ", str(text)).strip()


def _make_excerpt(text: str | None, limit: int = _EXCERPT_LIMIT) -> str:
    """截取帖子摘要，最多 ``limit`` 个字符（按 Python 字符计）。"""
    return _clean_text(text)[:limit]


def _normalise_label(label: str, score: float) -> str:
    """把未知标签归一为五档标签之一。"""
    if label in SENTIMENT_LABELS:
        return label
    return label_from_score(score)


def _touch_time(acc: _StockAcc, timestamp: datetime | None) -> None:
    if timestamp is None:
        return
    if acc.first_seen_at is None or timestamp < acc.first_seen_at:
        acc.first_seen_at = timestamp
    if acc.last_seen_at is None or timestamp > acc.last_seen_at:
        acc.last_seen_at = timestamp


def _dedupe_threads(threads: Iterable[ThreadInfo] | None) -> list[ThreadInfo]:
    """按 tid 去重并保持输入顺序。"""
    result: list[ThreadInfo] = []
    seen: set[Any] = set()
    for index, thread in enumerate(threads or []):
        key = getattr(thread, "tid", "") or f"__row_{index}"
        if key in seen:
            continue
        seen.add(key)
        result.append(thread)
    return result


def _heat_component(value: int, maximum: int, logarithmic: bool = False) -> float:
    """计算热度分项；分母 <= 0 时返回 0。"""
    if maximum <= 0 or value <= 0:
        return 0.0
    if logarithmic:
        denominator = math.log1p(maximum)
        if denominator <= 0:
            return 0.0
        return math.log1p(value) / denominator
    return value / maximum


def _greed_fear(emotion_index: float) -> str:
    if emotion_index < 20:
        return "极度恐惧"
    if emotion_index < 40:
        return "恐惧"
    if emotion_index < 60:
        return "中性"
    if emotion_index < 80:
        return "贪婪"
    return "极度贪婪"


# ------------------------------------------------------------
# 热词
# ------------------------------------------------------------
def _entropy(counter: Counter[str]) -> float:
    """计算一个上下文分布的信息熵（用于判断词边界是否稳定）。"""
    total = sum(counter.values())
    if total <= 1:
        return 0.0
    entropy = 0.0
    for count in counter.values():
        if count <= 0:
            continue
        probability = count / total
        entropy -= probability * math.log(probability)
    return entropy


def _extract_hot_keywords(analyses: list[PostAnalysis]) -> list[dict[str, Any]]:
    """从帖子正文提取高频 2~4 字中文词。

    实现保持轻量：按中文连续片段切分 → 生成 2~4 字 n-gram → 停用词过滤 →
    用左右邻字符的多样性剔除跨词边界的组合 → 合并被更长且不更冷门的候选包含
    的短词 → 取前 10。若所有候选的上下文都完全单一（例如同一句话被反复粘贴），
    则退化为纯词频排序。文本过短时返回空列表。
    """
    fragments: list[str] = []
    for analysis in analyses:
        content = _clean_text(analysis.post.content)
        if not content:
            continue
        for name in (analysis.stock_names or {}).values():
            if name and len(name) >= 2:
                content = content.replace(name, " ")
        fragments.extend(_CN_SEGMENT_RE.findall(content))

    total_chars = sum(len(fragment) for fragment in fragments)
    if total_chars < _HOT_KEYWORD_MIN_CHARS:
        return []

    counts: Counter[str] = Counter()
    for fragment in fragments:
        length = len(fragment)
        for n in range(2, 5):
            if length < n:
                break
            for start in range(length - n + 1):
                word = fragment[start : start + n]
                if len(set(word)) < 2:
                    continue
                if word in _STOP_WORDS:
                    continue
                if any(char in _PARTICLES for char in word):
                    continue
                if word[0] in _LEADING_STOP_CHARS:
                    continue
                counts[word] += 1

    if not counts:
        return []

    # 控制候选规模：高频优先，再计算上下文多样性。
    preliminary = sorted(
        ((word, count) for word, count in counts.items() if count >= _HOT_KEYWORD_MIN_COUNT),
        key=lambda item: (-item[1], -len(item[0]), item[0]),
    )[:_HOT_KEYWORD_CANDIDATE_LIMIT]
    if not preliminary:
        return []

    candidate_counts = dict(preliminary)
    candidate_set = set(candidate_counts)
    left_contexts: dict[str, Counter[str]] = {
        word: Counter() for word in candidate_set
    }
    right_contexts: dict[str, Counter[str]] = {
        word: Counter() for word in candidate_set
    }

    # 真正的词，其左右邻字符通常比较多样；跨词边界的 n-gram 邻字往往固定。
    for fragment in fragments:
        length = len(fragment)
        for n in range(2, 5):
            if length < n:
                break
            for start in range(length - n + 1):
                word = fragment[start : start + n]
                if word not in candidate_set:
                    continue
                left = fragment[start - 1] if start > 0 else "\x00"
                right = fragment[start + n] if start + n < length else "\x01"
                left_contexts[word][left] += 1
                right_contexts[word][right] += 1

    scored: dict[str, float] = {}
    for word, count in preliminary:
        boundary = _entropy(left_contexts[word]) + _entropy(right_contexts[word])
        if boundary <= 0.0:
            continue
        # 词频为主，词边界越清晰、词越长，排序越靠前。
        scored[word] = count * (1.0 + boundary) * (1.0 + 0.15 * (len(word) - 2))

    # 上下文完全单一时无法判断词边界，退化为纯词频，避免热词恒为空。
    if not scored:
        scored = {word: float(count) for word, count in preliminary}

    ordered = sorted(scored.items(), key=lambda item: (-item[1], -len(item[0]), item[0]))
    kept: dict[str, float] = {}
    for word, score in ordered:
        if any(word in longer and longer_score >= score for longer, longer_score in kept.items()):
            continue
        kept[word] = score

    ranked = sorted(kept, key=lambda word: (-scored[word], -len(word), word))
    return [
        {"word": word, "count": candidate_counts[word]}
        for word in ranked[:_HOT_KEYWORD_LIMIT]
    ]


# ------------------------------------------------------------
# 聚合器
# ------------------------------------------------------------
class BoardAggregator:
    """把一批 :class:`PostAnalysis` 聚合为板块级 :class:`BoardReport`。

    Args:
        previous_heat: 上一快照的 ``code -> heat`` 映射，用于计算 ``trend``。
            也可以直接复用上一份报告的 ``StockStat.heat``。
        min_post_count: 个股保留的最小帖子数。默认 1（全部保留），
            传 2 可过滤只被提到一次的噪声个股。
    """

    def __init__(
        self,
        previous_heat: dict[str, float] | None = None,
        min_post_count: int = 1,
    ) -> None:
        self.previous_heat: dict[str, float] = dict(previous_heat or {})
        self.min_post_count: int = max(1, int(min_post_count))

    # ------------------------------------------------------------------
    # 公开入口
    # ------------------------------------------------------------------
    def aggregate(
        self,
        stid: str,
        analyses: list[PostAnalysis],
        threads: list[ThreadInfo] | None = None,
        generated_at: datetime | None = None,
    ) -> BoardReport:
        """聚合帖子分析结果，返回可直接存储/展示的 ``BoardReport``。

        ``min_post_count`` 在统计与热度计算完成后作为「保留阈值」应用：
        被过滤的股票仍参与本批次 ``max_*`` 分母，但不会出现在返回的
        ``report.stocks`` 中。``threads`` 只用于回填报告的主题列表；
        ``summary.total_threads`` 以帖子中实际出现的主题数为准，并去重。
        """
        generated_at = generated_at or datetime.now()
        analyses = list(analyses or [])
        supplied_threads = _dedupe_threads(threads)

        accumulators: dict[str, _StockAcc] = {}
        seen_authors: set[str] = set()
        post_thread_ids: list[str] = []
        post_thread_id_set: set[str] = set()

        label_counts: dict[str, int] = {label: 0 for label in SENTIMENT_LABELS}
        post_scores: list[float] = []
        sentiment_weight_sum = 0.0
        sentiment_value_sum = 0.0

        for analysis in analyses:
            post = analysis.post
            sentiment = analysis.sentiment
            score = _clamp(float(getattr(sentiment, "score", 0.0) or 0.0), -1.0, 1.0)
            confidence = _clamp(
                float(getattr(sentiment, "confidence", 0.0) or 0.0), 0.0, 1.0
            )
            label = _normalise_label(
                str(getattr(sentiment, "label", "") or ""), score
            )

            author = (post.author or post.author_uid or "").strip()
            if author:
                seen_authors.add(author)

            if post.tid:
                post_thread_ids.append(post.tid)
                post_thread_id_set.add(post.tid)

            # 帖子级（板块概览）权重不包含主楼加成，但包含高楼层主题权重。
            thread_weight = max(
                0.5, min(2.0, float(getattr(analysis, "thread_weight", 1.0) or 1.0))
            )
            post_weight = max(confidence, 0.1) * thread_weight
            sentiment_weight_sum += post_weight
            sentiment_value_sum += post_weight * score
            post_scores.append(score)
            label_counts[label] = label_counts.get(label, 0) + 1

            # ``stocks`` 是契约中的权威代码集合；为空时才回退到两个映射的键。
            codes_source = list(analysis.stocks or [])
            if not codes_source:
                codes_source = list((analysis.stock_mentions or {}).keys())
            if not codes_source:
                codes_source = list((analysis.stock_names or {}).keys())
            codes = [str(code) for code in dict.fromkeys(codes_source) if code]

            excerpt = _make_excerpt(post.content)
            for code in codes:
                code = str(code)
                acc = accumulators.get(code)
                if acc is None:
                    acc = _StockAcc(code=code)
                    accumulators[code] = acc

                name = (analysis.stock_names or {}).get(code)
                if name and not acc.name:
                    acc.name = str(name)

                raw_mentions = (analysis.stock_mentions or {}).get(code)
                try:
                    mentions = int(raw_mentions) if raw_mentions is not None else 1
                except (TypeError, ValueError):
                    mentions = 1
                acc.mentions += mentions if mentions > 0 else 1

                acc.post_count += 1
                if post.is_main_post:
                    acc.main_post_count += 1
                if author:
                    acc.authors.add(author)
                if post.tid and post.tid not in acc.thread_ids:
                    acc.thread_ids.add(post.tid)
                    acc.thread_order.append(post.tid)

                if label in _BULLISH_LABELS:
                    acc.bullish_posts += 1
                elif label in _BEARISH_LABELS:
                    acc.bearish_posts += 1
                else:
                    acc.neutral_posts += 1

                weight = (
                    max(confidence, 0.1)
                    * thread_weight
                    * (1.5 if post.is_main_post else 1.0)
                )
                acc.sentiment_weight_sum += weight
                acc.sentiment_value_sum += weight * score
                acc.confidence_weight_sum += weight
                acc.confidence_value_sum += weight * confidence

                _touch_time(acc, post.timestamp)

                evidence = StockEvidence(
                    post_id=post.post_id,
                    tid=post.tid,
                    floor=post.floor,
                    excerpt=excerpt,
                    sentiment=score,
                    label=label,
                    author=post.author,
                    timestamp=post.timestamp,
                )
                evidence_rank = abs(score) * confidence
                acc.evidence.append((evidence_rank, len(acc.evidence), evidence))

        # ---------------- 热度分母（本次批次所有股票） ----------------
        max_post = max((acc.post_count for acc in accumulators.values()), default=0)
        max_authors = max((len(acc.authors) for acc in accumulators.values()), default=0)
        max_threads = max((len(acc.thread_ids) for acc in accumulators.values()), default=0)
        max_main = max((acc.main_post_count for acc in accumulators.values()), default=0)

        stats: list[StockStat] = []
        for acc in accumulators.values():
            if acc.post_count < self.min_post_count:
                continue

            heat = 100.0 * (
                0.45 * _heat_component(acc.post_count, max_post, logarithmic=True)
                + 0.30 * _heat_component(len(acc.authors), max_authors)
                + 0.15 * _heat_component(len(acc.thread_ids), max_threads)
                + 0.10 * _heat_component(acc.main_post_count, max_main)
            )

            sentiment_value = (
                acc.sentiment_value_sum / acc.sentiment_weight_sum
                if acc.sentiment_weight_sum > 0
                else 0.0
            )
            confidence_value = (
                acc.confidence_value_sum / acc.confidence_weight_sum
                if acc.confidence_weight_sum > 0
                else 0.0
            )

            score_value = 0.5 * heat + 0.5 * ((sentiment_value + 1.0) / 2.0 * 100.0)

            previous = self.previous_heat.get(acc.code)
            if previous is None:
                trend = 0.0
            else:
                trend = _clamp((heat - float(previous)) / 100.0, -1.0, 1.0)

            top_evidence = [
                item[2]
                for item in sorted(acc.evidence, key=lambda item: (-item[0], item[1]))[
                    :_EVIDENCE_LIMIT
                ]
            ]

            stats.append(
                StockStat(
                    code=acc.code,
                    name=acc.name,
                    mentions=acc.mentions,
                    post_count=acc.post_count,
                    thread_count=len(acc.thread_ids),
                    unique_authors=len(acc.authors),
                    main_post_count=acc.main_post_count,
                    bullish_posts=acc.bullish_posts,
                    bearish_posts=acc.bearish_posts,
                    neutral_posts=acc.neutral_posts,
                    sentiment=sentiment_value,
                    sentiment_confidence=confidence_value,
                    heat=heat,
                    score=round(score_value, 2),
                    trend=trend,
                    first_seen_at=acc.first_seen_at,
                    last_seen_at=acc.last_seen_at,
                    threads=list(acc.thread_order),
                    evidence=top_evidence,
                )
            )

        # score 降序；同分时用热度、提及数和代码保证结果稳定。
        stats.sort(key=lambda stat: (-stat.score, -stat.heat, -stat.mentions, stat.code))
        for rank, stat in enumerate(stats, start=1):
            stat.rank = rank

        summary = self._build_summary(
            stid=stid,
            generated_at=generated_at,
            analyses=analyses,
            label_counts=label_counts,
            post_scores=post_scores,
            sentiment_weight_sum=sentiment_weight_sum,
            sentiment_value_sum=sentiment_value_sum,
            unique_authors=len(seen_authors),
            post_thread_ids=post_thread_ids,
            post_thread_id_set=post_thread_id_set,
            supplied_threads=supplied_threads,
        )

        meta = {
            "analyzed_at": generated_at.isoformat(),
            "post_count": len(analyses),
            "unique_authors": len(seen_authors),
            "engine_version": "v2",
            "stid": stid,
        }

        return BoardReport(
            stid=stid,
            generated_at=generated_at,
            summary=summary,
            stocks=stats,
            signals=[],
            threads=supplied_threads,
            meta=meta,
        )

    # ------------------------------------------------------------------
    # 板块概览
    # ------------------------------------------------------------------
    def _build_summary(
        self,
        *,
        stid: str,
        generated_at: datetime,
        analyses: list[PostAnalysis],
        label_counts: dict[str, int],
        post_scores: list[float],
        sentiment_weight_sum: float,
        sentiment_value_sum: float,
        unique_authors: int,
        post_thread_ids: list[str],
        post_thread_id_set: set[str],
        supplied_threads: list[ThreadInfo],
    ) -> MarketSummary:
        analyzed_posts = len(analyses)
        total_posts = analyzed_posts  # 输入即已分析的帖子，二者当前一致。
        total_threads = (
            len(post_thread_id_set) if post_thread_ids else len(supplied_threads)
        )

        avg_sentiment = (
            sentiment_value_sum / sentiment_weight_sum
            if sentiment_weight_sum > 0
            else 0.0
        )

        if analyzed_posts > 0:
            bullish_count = label_counts.get(BULLISH, 0) + label_counts.get(
                STRONG_BULLISH, 0
            )
            bearish_count = label_counts.get(BEARISH, 0) + label_counts.get(
                STRONG_BEARISH, 0
            )
            bullish_ratio = bullish_count / analyzed_posts
            bearish_ratio = bearish_count / analyzed_posts
            neutral_ratio = label_counts.get(NEUTRAL, 0) / analyzed_posts
        else:
            bullish_ratio = bearish_ratio = neutral_ratio = 0.0

        if analyzed_posts == 0:
            emotion_index = 50.0
        else:
            # 中性占一半权重：全中性 => 0.5；全看涨 => 1；全看跌 => 0。
            bullish_normalised = bullish_ratio + 0.5 * neutral_ratio
            emotion_index = _clamp(
                100.0
                * (
                    0.6 * ((avg_sentiment + 1.0) / 2.0)
                    + 0.4 * bullish_normalised
                ),
                0.0,
                100.0,
            )

        if len(post_scores) >= 2:
            dispersion = min(1.0, statistics.pstdev(post_scores) * 2.0)
        else:
            dispersion = 0.0

        notes = self._build_notes(
            analyzed_posts=analyzed_posts,
            dispersion=dispersion,
            bullish_ratio=bullish_ratio,
            bearish_ratio=bearish_ratio,
        )

        return MarketSummary(
            stid=stid,
            generated_at=generated_at,
            total_threads=total_threads,
            total_posts=total_posts,
            analyzed_posts=analyzed_posts,
            unique_authors=unique_authors,
            emotion_index=emotion_index,
            greed_fear=_greed_fear(emotion_index),
            avg_sentiment=avg_sentiment,
            dispersion=dispersion,
            bullish_ratio=bullish_ratio,
            bearish_ratio=bearish_ratio,
            neutral_ratio=neutral_ratio,
            sentiment_distribution=dict(label_counts),
            hot_keywords=_extract_hot_keywords(analyses),
            notes=notes,
        )

    @staticmethod
    def _build_notes(
        *,
        analyzed_posts: int,
        dispersion: float,
        bullish_ratio: float,
        bearish_ratio: float,
    ) -> list[str]:
        """根据样本量与分歧度给出 1~3 条中文提示。"""
        if analyzed_posts == 0:
            return ["无分析数据：帖子数为 0，板块情绪与个股结论均不可用。"]

        notes: list[str] = []
        if analyzed_posts < 30:
            notes.append(f"样本偏小（仅 {analyzed_posts} 帖），结论仅供参考。")
        elif analyzed_posts < 100:
            notes.append(f"样本量中等（{analyzed_posts} 帖），建议结合更长周期数据验证。")

        if dispersion > 0.6:
            notes.append(f"多空分歧显著（分歧度 {dispersion:.2f}），个股方向稳定性偏低。")

        if bullish_ratio >= 0.7:
            notes.append(
                f"看涨情绪高度集中（看涨占比 {bullish_ratio:.0%}），注意情绪透支与回落风险。"
            )
        elif bearish_ratio >= 0.7:
            notes.append(
                f"看空情绪高度集中（看空占比 {bearish_ratio:.0%}），注意超跌反弹风险。"
            )

        if not notes:
            notes.append(f"样本量充足（{analyzed_posts} 帖），情绪分布相对均衡。")
        return notes[:3]
