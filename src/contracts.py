"""
NGAQuant v2 共享数据契约
========================

所有分析模块（爬虫 / 情感 / 股票 / 聚合 / 存储 / Web）之间的数据交换都使用
本文件中的 dataclass。任何模块都不得私自改变字段名，否则会破坏下游。

约定：
    * 所有时间使用 naive local datetime（Asia/Shanghai），除非显式标注。
    * sentiment 连续分数统一为 -1.0（极度看空）~ +1.0（极度看多）。
    * 五档标签使用英文常量，展示层负责翻译成中文。
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any, Dict, List, Optional


# ============================================================
# 情感标签（五档）
# ============================================================
STRONG_BULLISH = "strong_bullish"
BULLISH = "bullish"
NEUTRAL = "neutral"
BEARISH = "bearish"
STRONG_BEARISH = "strong_bearish"

SENTIMENT_LABELS = [STRONG_BULLISH, BULLISH, NEUTRAL, BEARISH, STRONG_BEARISH]

SENTIMENT_LABEL_CN = {
    STRONG_BULLISH: "强烈看涨",
    BULLISH: "看涨",
    NEUTRAL: "中性",
    BEARISH: "看跌",
    STRONG_BEARISH: "强烈看跌",
}

# 中文旧标签 -> 英文常量
CN_TO_LABEL = {
    "强烈看涨": STRONG_BULLISH,
    "看涨": BULLISH,
    "轻度看涨": BULLISH,
    "中性": NEUTRAL,
    "轻度看跌": BEARISH,
    "看跌": BEARISH,
    "强烈看跌": STRONG_BEARISH,
}


def label_from_score(score: float) -> str:
    """把 -1..1 的连续情绪分会映射到五档标签。"""
    if score >= 0.45:
        return STRONG_BULLISH
    if score >= 0.12:
        return BULLISH
    if score <= -0.45:
        return STRONG_BEARISH
    if score <= -0.12:
        return BEARISH
    return NEUTRAL


def label_cn(label: str) -> str:
    return SENTIMENT_LABEL_CN.get(label, "中性")


# ============================================================
# 爬虫层
# ============================================================
@dataclass
class ThreadInfo:
    """板块列表里的一条主题帖。"""
    tid: str
    title: str
    author: str = ""
    author_uid: str = ""
    reply_count: int = 0
    last_post_at: Optional[datetime] = None
    stid: str = ""
    url: str = ""

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["last_post_at"] = self.last_post_at.isoformat() if self.last_post_at else None
        return d


@dataclass
class PostData:
    """一个楼层。"""
    post_id: str          # NGA pid；拿不到时退化为 f"{tid}_{floor}"
    tid: str
    floor: int = 0
    author: str = ""
    author_uid: str = ""
    content: str = ""
    timestamp: Optional[datetime] = None
    is_main_post: bool = False
    likes: int = 0

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["timestamp"] = self.timestamp.isoformat() if self.timestamp else None
        return d


# ============================================================
# 情感层
# ============================================================
@dataclass
class SentimentScore:
    """单条文本的情感结果。"""
    label: str = NEUTRAL
    score: float = 0.0            # -1..1
    confidence: float = 0.0       # 0..1
    bullish_hits: int = 0
    bearish_hits: int = 0
    reasons: List[str] = field(default_factory=list)
    engine: str = "lexicon"       # lexicon / llm / hybrid

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PostAnalysis:
    """帖子 + 情感 + 命中的股票，是聚合层的输入。"""
    post: PostData
    sentiment: SentimentScore
    stocks: List[str] = field(default_factory=list)  # 去重后的股票代码
    stock_mentions: Dict[str, int] = field(default_factory=dict)  # code -> 别名出现次数
    stock_names: Dict[str, str] = field(default_factory=dict)     # code -> 规范名称
    thread_reply_count: int = 0      # 所属主题的总回复数（楼数）
    thread_weight: float = 1.0       # 高楼层主题权重，1.0~1.5

    def to_dict(self) -> Dict[str, Any]:
        return {
            "post": self.post.to_dict(),
            "sentiment": self.sentiment.to_dict(),
            "stocks": list(self.stocks),
            "stock_mentions": dict(self.stock_mentions),
            "stock_names": dict(self.stock_names),
            "thread_reply_count": self.thread_reply_count,
            "thread_weight": self.thread_weight,
        }


# ============================================================
# 聚合层
# ============================================================
@dataclass
class StockEvidence:
    """支撑某只股票结论的一条证据。"""
    post_id: str
    tid: str
    floor: int
    excerpt: str
    sentiment: float
    label: str
    author: str = ""
    timestamp: Optional[datetime] = None

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["timestamp"] = self.timestamp.isoformat() if self.timestamp else None
        return d


@dataclass
class StockStat:
    """单只股票在时间段内的讨论统计。"""
    code: str
    name: str
    market: str = ""

    mentions: int = 0              # 别名出现总次数
    post_count: int = 0            # 提及该股的帖子数
    thread_count: int = 0          # 涉及的主题帖数
    unique_authors: int = 0
    main_post_count: int = 0       # 出现在主楼的次数（更值钱）

    bullish_posts: int = 0
    bearish_posts: int = 0
    neutral_posts: int = 0

    sentiment: float = 0.0         # -1..1，帖子级加权
    sentiment_confidence: float = 0.0
    heat: float = 0.0              # 0..100 关注度
    score: float = 0.0             # 0..100 综合分
    rank: int = 0
    trend: float = 0.0             # 相对上一快照的热度变化（-1..1）

    first_seen_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    threads: List[str] = field(default_factory=list)
    evidence: List[StockEvidence] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "market": self.market,
            "mentions": self.mentions,
            "post_count": self.post_count,
            "thread_count": self.thread_count,
            "unique_authors": self.unique_authors,
            "main_post_count": self.main_post_count,
            "bullish_posts": self.bullish_posts,
            "bearish_posts": self.bearish_posts,
            "neutral_posts": self.neutral_posts,
            "sentiment": round(self.sentiment, 4),
            "sentiment_confidence": round(self.sentiment_confidence, 4),
            "heat": round(self.heat, 2),
            "score": round(self.score, 2),
            "rank": self.rank,
            "trend": round(self.trend, 4),
            "first_seen_at": self.first_seen_at.isoformat() if self.first_seen_at else None,
            "last_seen_at": self.last_seen_at.isoformat() if self.last_seen_at else None,
            "threads": list(self.threads),
            "evidence": [e.to_dict() for e in self.evidence],
        }


@dataclass
class MarketSummary:
    """整个板块的情绪概览。"""
    stid: str = ""
    generated_at: Optional[datetime] = None
    total_threads: int = 0
    total_posts: int = 0
    analyzed_posts: int = 0
    unique_authors: int = 0

    emotion_index: float = 50.0    # 0..100
    greed_fear: str = "中性"        # 极度恐惧/恐惧/中性/贪婪/极度贪婪
    avg_sentiment: float = 0.0     # -1..1
    dispersion: float = 0.0        # 0..1 分歧度（越高越吵）

    bullish_ratio: float = 0.0
    bearish_ratio: float = 0.0
    neutral_ratio: float = 0.0

    sentiment_distribution: Dict[str, int] = field(default_factory=dict)
    hot_keywords: List[Dict[str, Any]] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["generated_at"] = self.generated_at.isoformat() if self.generated_at else None
        return d


@dataclass
class SignalItem:
    """一条可执行信号。"""
    stock_code: str
    stock_name: str
    market: str = ""
    action: str = "观察"            # 关注 / 观察 / 规避 / 反向警惕
    signal_type: str = ""          # consensus_bullish / consensus_bearish / divergence / crowded / emerging / contrarian
    score: float = 50.0            # 0..100
    confidence: float = 0.0        # 0..1
    reason: str = ""
    risk: str = ""
    mentions: int = 0
    sentiment: float = 0.0
    heat: float = 0.0
    evidence: List[str] = field(default_factory=list)  # 证据摘要

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BoardReport:
    """一次完整分析的产物；Web、CLI、推送共用。"""
    stid: str
    generated_at: datetime
    summary: MarketSummary
    stocks: List[StockStat] = field(default_factory=list)
    signals: List[SignalItem] = field(default_factory=list)
    threads: List[ThreadInfo] = field(default_factory=list)
    meta: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stid": self.stid,
            "generated_at": self.generated_at.isoformat(),
            "summary": self.summary.to_dict(),
            "stocks": [s.to_dict() for s in self.stocks],
            "signals": [s.to_dict() for s in self.signals],
            "threads": [t.to_dict() for t in self.threads],
            "meta": dict(self.meta),
        }
