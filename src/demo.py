"""内置示例报告：没有 Cookie / 没有历史数据时用于预览与自检。

数据是手工构造的（不是真实行情），仅用于验证展示层和演示指标含义。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import List

from src.contracts import (
    BoardReport,
    MarketSummary,
    SignalItem,
    StockEvidence,
    StockStat,
    ThreadInfo,
)


def _evidence(tid: str, floor: int, author: str, excerpt: str, score: float, label: str, hours: int) -> StockEvidence:
    return StockEvidence(
        post_id=f"{tid}_{floor}",
        tid=tid,
        floor=floor,
        author=author,
        excerpt=excerpt,
        sentiment=score,
        label=label,
        timestamp=datetime.now() - timedelta(hours=hours),
    )


def build_demo_report(stid: str = "47206901") -> BoardReport:
    """构造一份覆盖全部展示分支的示例报告。"""
    now = datetime.now()

    stocks = [
        StockStat(
            code="300750", name="宁德时代", market="SZ",
            mentions=31, post_count=18, thread_count=4, unique_authors=12, main_post_count=2,
            bullish_posts=12, bearish_posts=3, neutral_posts=3,
            sentiment=0.41, sentiment_confidence=0.72, heat=86.0, score=78.4, rank=1, trend=0.18,
            first_seen_at=now - timedelta(days=3), last_seen_at=now,
            threads=["42510001", "42510002"],
            evidence=[
                _evidence("42510001", 0, "牛头人", "300750 放量突破，新能源反转，先上一半仓位。", 0.82, "strong_bullish", 2),
                _evidence("42510001", 6, "韭菜甲", "宁王这波是真龙头，回调就是机会。", 0.55, "bullish", 1),
            ],
        ),
        StockStat(
            code="600519", name="贵州茅台", market="SH",
            mentions=22, post_count=12, thread_count=3, unique_authors=9, main_post_count=1,
            bullish_posts=5, bearish_posts=4, neutral_posts=3,
            sentiment=0.05, sentiment_confidence=0.48, heat=68.0, score=61.2, rank=2, trend=-0.06,
            first_seen_at=now - timedelta(days=5), last_seen_at=now,
            threads=["42510003"],
            evidence=[
                _evidence("42510003", 0, "老股民", "茅台跌停，感觉还没到底，先别接。", -0.72, "strong_bearish", 4),
                _evidence("42510003", 9, "价值派", "长期还是好公司，这个位置可以慢慢买。", 0.36, "bullish", 3),
            ],
        ),
        StockStat(
            code="601127", name="赛力斯", market="SH",
            mentions=19, post_count=10, thread_count=2, unique_authors=8, main_post_count=1,
            bullish_posts=6, bearish_posts=2, neutral_posts=2,
            sentiment=0.33, sentiment_confidence=0.61, heat=72.0, score=66.5, rank=3, trend=0.42,
            first_seen_at=now - timedelta(days=2), last_seen_at=now,
            threads=["42510004"],
            evidence=[
                _evidence("42510004", 0, "赛皇信徒", "问界订单爆了，赛力斯看到 150。", 0.88, "strong_bullish", 1),
            ],
        ),
        StockStat(
            code="300308", name="中际旭创", market="SZ",
            mentions=14, post_count=8, thread_count=2, unique_authors=6, main_post_count=0,
            bullish_posts=5, bearish_posts=1, neutral_posts=2,
            sentiment=0.38, sentiment_confidence=0.57, heat=61.0, score=62.8, rank=4, trend=0.31,
            first_seen_at=now - timedelta(days=1), last_seen_at=now,
            threads=["42510005"],
            evidence=[
                _evidence("42510005", 0, "光模块观察", "800G 需求超预期，旭创业绩要爆。", 0.66, "bullish", 2),
            ],
        ),
        StockStat(
            code="601088", name="中国神华", market="SH",
            mentions=11, post_count=7, thread_count=2, unique_authors=5, main_post_count=0,
            bullish_posts=4, bearish_posts=1, neutral_posts=2,
            sentiment=0.28, sentiment_confidence=0.52, heat=52.0, score=57.6, rank=5, trend=0.05,
            first_seen_at=now - timedelta(days=1), last_seen_at=now,
            threads=["42510006"],
            evidence=[
                _evidence("42510006", 0, "红利党", "神华股息率还有 6%，跌下来就是机会。", 0.42, "bullish", 5),
            ],
        ),
        StockStat(
            code="000001", name="平安银行", market="SZ",
            mentions=9, post_count=6, thread_count=1, unique_authors=4, main_post_count=1,
            bullish_posts=1, bearish_posts=4, neutral_posts=1,
            sentiment=-0.35, sentiment_confidence=0.6, heat=45.0, score=37.5, rank=6, trend=-0.12,
            first_seen_at=now - timedelta(days=2), last_seen_at=now,
            threads=["42510007"],
            evidence=[
                _evidence("42510007", 0, "银行黑", "平安银行不良率又上来了，别碰。", -0.7, "strong_bearish", 6),
            ],
        ),
        StockStat(
            code="002594", name="比亚迪", market="SZ",
            mentions=8, post_count=5, thread_count=2, unique_authors=4, main_post_count=0,
            bullish_posts=2, bearish_posts=1, neutral_posts=2,
            sentiment=0.12, sentiment_confidence=0.44, heat=40.0, score=46.0, rank=7, trend=0.02,
            first_seen_at=now - timedelta(days=1), last_seen_at=now,
            threads=["42510002"],
            evidence=[],
        ),
    ]

    signals = [
        SignalItem(
            stock_code="300750", stock_name="宁德时代", market="SZ", action="关注",
            signal_type="consensus_bullish", score=78.4, confidence=0.66,
            reason="18 帖提及，看多占比 67%，净情绪 +0.41，独立作者 12 人",
            risk="样本仍偏小；板块整体偏热，注意追高风险",
            mentions=31, sentiment=0.41, heat=86.0,
            evidence=["42510001#0 牛头人：300750 放量突破，先上一半仓位", "42510001#6 韭菜甲：回调就是机会"],
        ),
        SignalItem(
            stock_code="600519", stock_name="贵州茅台", market="SH", action="观察",
            signal_type="divergence", score=61.2, confidence=0.48,
            reason="12 帖提及，多空分歧显著（看多 5 / 看空 4），净情绪接近 0",
            risk="多空判断冲突，方向未定；白酒基本面仍在磨底",
            mentions=22, sentiment=0.05, heat=68.0,
            evidence=["42510003#0 老股民：感觉还没到底", "42510003#9 价值派：可以慢慢买"],
        ),
        SignalItem(
            stock_code="601127", stock_name="赛力斯", market="SH", action="反向警惕",
            signal_type="crowded", score=72.0, confidence=0.42,
            reason="热度 72，板块情绪 63，讨论集中且预期一致，属于拥挤交易",
            risk="一致预期越强，兑现时波动越大；不适合追高",
            mentions=19, sentiment=0.33, heat=72.0,
            evidence=["42510004#0 赛皇信徒：看到 150"],
        ),
        SignalItem(
            stock_code="300308", stock_name="中际旭创", market="SZ", action="关注",
            signal_type="emerging", score=62.8, confidence=0.5,
            reason="热度较上次快照 +0.31，8 帖提及，讨论正在升温",
            risk="趋势刚起，样本少；光模块波动大",
            mentions=14, sentiment=0.38, heat=61.0,
            evidence=["42510005#0 光模块观察：800G 需求超预期"],
        ),
        SignalItem(
            stock_code="601088", stock_name="中国神华", market="SH", action="关注",
            signal_type="contrarian", score=57.6, confidence=0.46,
            reason="板块情绪偏谨慎，神华净情绪 +0.28，属于逆势被看多的红利标的",
            risk="红利股受利率与煤价影响，防守属性不等于不会跌",
            mentions=11, sentiment=0.28, heat=52.0,
            evidence=["42510006#0 红利党：股息率还有 6%"],
        ),
        SignalItem(
            stock_code="000001", stock_name="平安银行", market="SZ", action="规避",
            signal_type="consensus_bearish", score=37.5, confidence=0.58,
            reason="6 帖提及，看空占比 67%，净情绪 -0.35",
            risk="银行板块受地产风险与息差压制；情绪面偏空",
            mentions=9, sentiment=-0.35, heat=45.0,
            evidence=["42510007#0 银行黑：不良率又上来了"],
        ),
    ]

    threads: List[ThreadInfo] = [
        ThreadInfo(tid="42510001", title="宁德时代这波能走多远？", author="牛头人", author_uid="1001",
                   reply_count=86, last_post_at=now - timedelta(minutes=18), stid=stid),
        ThreadInfo(tid="42510003", title="茅台跌破 1400，是机会还是陷阱", author="老股民", author_uid="1002",
                   reply_count=64, last_post_at=now - timedelta(minutes=42), stid=stid),
        ThreadInfo(tid="42510004", title="赛力斯订单跟踪帖", author="赛皇信徒", author_uid="1003",
                   reply_count=51, last_post_at=now - timedelta(hours=1), stid=stid),
        ThreadInfo(tid="42510005", title="光模块 800G 产业链讨论", author="光模块观察", author_uid="1004",
                   reply_count=37, last_post_at=now - timedelta(hours=2), stid=stid),
        ThreadInfo(tid="42510007", title="银行股还有救吗", author="银行黑", author_uid="1005",
                   reply_count=29, last_post_at=now - timedelta(hours=3), stid=stid),
    ]

    summary = MarketSummary(
        stid=stid,
        generated_at=now,
        total_threads=42,
        total_posts=1268,
        analyzed_posts=1180,
        unique_authors=317,
        emotion_index=63.2,
        greed_fear="贪婪",
        avg_sentiment=0.18,
        dispersion=0.38,
        bullish_ratio=0.54,
        bearish_ratio=0.21,
        neutral_ratio=0.25,
        sentiment_distribution={
            "strong_bullish": 268,
            "bullish": 369,
            "neutral": 295,
            "bearish": 160,
            "strong_bearish": 88,
        },
        hot_keywords=[
            {"word": "降准", "count": 26},
            {"word": "光模块", "count": 21},
            {"word": "红利", "count": 18},
            {"word": "抄底", "count": 16},
            {"word": "割肉", "count": 13},
        ],
        notes=[
            "示例数据：用于预览界面，不代表真实行情。",
            "样本 1180 楼，情绪偏贪婪但分歧度 0.38，追高需谨慎。",
        ],
    )

    return BoardReport(
        stid=stid,
        generated_at=now,
        summary=summary,
        stocks=stocks,
        signals=signals,
        threads=threads,
        meta={"engine": "demo", "demo": True, "post_count": 1268, "duration_sec": 0.0},
    )
