"""generate_signals 离线单元测试。

直接构造 StockStat / BoardReport，不依赖 BoardAggregator 的统计细节。
"""
from datetime import datetime

import pytest

from src.analyzer.signals import generate_signals
from src.contracts import (
    STRONG_BEARISH,
    STRONG_BULLISH,
    BoardReport,
    MarketSummary,
    StockEvidence,
    StockStat,
)

STID = "47206901"
NOW = datetime(2026, 1, 5, 10, 0, 0)
FORBIDDEN_WORDS = ("必涨", "必跌", "保证收益")


def make_stat(
    code: str = "600519",
    name: str = "贵州茅台",
    *,
    sentiment: float = 0.0,
    post_count: int = 8,
    bullish: int = 5,
    bearish: int = 2,
    neutral: int = 1,
    heat: float = 60.0,
    trend: float = 0.0,
    mentions: int | None = None,
    evidence: list[StockEvidence] | None = None,
    market: str = "SH",
) -> StockStat:
    """构造单只股票统计。"""
    return StockStat(
        code=code,
        name=name,
        market=market,
        mentions=post_count if mentions is None else mentions,
        post_count=post_count,
        thread_count=2,
        unique_authors=3,
        main_post_count=1,
        bullish_posts=bullish,
        bearish_posts=bearish,
        neutral_posts=neutral,
        sentiment=sentiment,
        sentiment_confidence=0.6,
        heat=heat,
        score=70.0,
        rank=1,
        trend=trend,
        evidence=evidence or [],
    )


def make_report(
    stocks: list[StockStat],
    *,
    emotion_index: float = 50.0,
) -> BoardReport:
    """构造只包含必要字段的板块报告。"""
    total_posts = sum(stat.post_count for stat in stocks)
    summary = MarketSummary(
        stid=STID,
        generated_at=NOW,
        total_threads=len(stocks),
        total_posts=total_posts,
        analyzed_posts=total_posts,
        unique_authors=len(stocks),
        emotion_index=emotion_index,
        greed_fear="中性",
    )
    return BoardReport(
        stid=STID,
        generated_at=NOW,
        summary=summary,
        stocks=stocks,
        meta={"engine_version": "v2"},
    )


def types_of(signals) -> set[str]:
    return {item.signal_type for item in signals}


class TestSignalRules:
    def test_consensus_bullish(self):
        stock = make_stat(sentiment=0.5, post_count=10, bullish=7, bearish=1, neutral=2)
        signals = generate_signals(make_report([stock], emotion_index=60.0))

        assert len(signals) == 1
        assert signals[0].signal_type == "consensus_bullish"
        assert signals[0].action == "关注"
        assert "10 帖提及" in signals[0].reason
        assert "70%" in signals[0].reason
        assert "+0.50" in signals[0].reason

    def test_consensus_bearish(self):
        stock = make_stat(
            sentiment=-0.5, post_count=10, bullish=1, bearish=7, neutral=2
        )
        signals = generate_signals(make_report([stock], emotion_index=40.0))

        assert len(signals) == 1
        assert signals[0].signal_type == "consensus_bearish"
        assert signals[0].action == "规避"
        assert "10 帖提及" in signals[0].reason
        assert "70%" in signals[0].reason
        assert "-0.50" in signals[0].reason

    def test_divergence(self):
        stock = make_stat(sentiment=0.0, post_count=8, bullish=3, bearish=3, neutral=2)
        signals = generate_signals(make_report([stock], emotion_index=50.0))

        assert len(signals) == 1
        assert signals[0].signal_type == "divergence"
        assert signals[0].action == "观察"
        assert "8 帖提及" in signals[0].reason

    def test_crowded(self):
        stock = make_stat(
            sentiment=0.2, post_count=6, bullish=4, bearish=1, neutral=1, heat=80.0
        )
        signals = generate_signals(make_report([stock], emotion_index=80.0))

        assert len(signals) == 1
        assert signals[0].signal_type == "crowded"
        assert signals[0].action == "反向警惕"
        assert "80.0" in signals[0].reason

    def test_contrarian(self):
        stock = make_stat(
            sentiment=0.3, post_count=4, bullish=2, bearish=1, neutral=1, heat=40.0
        )
        signals = generate_signals(make_report([stock], emotion_index=20.0))

        assert len(signals) == 1
        assert signals[0].signal_type == "contrarian"
        assert signals[0].action == "关注"
        assert "20.0" in signals[0].reason

    def test_emerging(self):
        stock = make_stat(
            sentiment=0.0, post_count=4, bullish=1, bearish=1, neutral=2,
            heat=40.0, trend=0.40,
        )
        signals = generate_signals(make_report([stock], emotion_index=50.0))

        assert len(signals) == 1
        assert signals[0].signal_type == "emerging"
        assert signals[0].action == "关注"
        assert "+0.40" in signals[0].reason


class TestSignalLimits:
    def test_min_posts_filters_consensus(self):
        stock = make_stat(sentiment=0.5, post_count=9, bullish=7, bearish=1, neutral=1)
        report = make_report([stock], emotion_index=60.0)

        assert types_of(generate_signals(report, min_posts=3)) == {"consensus_bullish"}
        assert generate_signals(report, min_posts=10) == []

    def test_top_n_caps_total(self):
        stocks = [
            make_stat(
                code=f"60{i:04d}",
                name=f"股票{i}",
                sentiment=0.5,
                post_count=10,
                bullish=7,
                bearish=1,
                neutral=2,
            )
            for i in range(20)
        ]
        signals = generate_signals(make_report(stocks, emotion_index=60.0), top_n=5)

        assert len(signals) == 5
        assert all(item.signal_type == "consensus_bullish" for item in signals)

    def test_max_two_signals_per_stock(self):
        stock = make_stat(
            sentiment=0.3,
            post_count=20,
            bullish=11,
            bearish=6,
            neutral=3,
            heat=75.0,
            trend=0.30,
        )
        report = make_report([stock], emotion_index=80.0)
        signals = generate_signals(report)

        # 该股同时满足 consensus_bullish / divergence / crowded / emerging。
        assert len({item.signal_type for item in signals}) <= 2
        assert len(signals) == 2
        assert all(item.stock_code == "600519" for item in signals)
        # 分数最高的两条：consensus_bullish 与 emerging。
        assert types_of(signals) == {"consensus_bullish", "emerging"}

    def test_top_n_zero_returns_empty(self):
        stock = make_stat(sentiment=0.5, post_count=10, bullish=7, bearish=1, neutral=2)
        assert generate_signals(make_report([stock]), top_n=0) == []


class TestSignalContent:
    def test_reason_risk_confidence_and_score(self):
        stocks = [
            make_stat(sentiment=0.5, post_count=10, bullish=7, bearish=1, neutral=2),
            make_stat(
                code="002594", name="比亚迪", sentiment=-0.5, post_count=10,
                bullish=1, bearish=7, neutral=2,
            ),
            make_stat(
                code="300750", name="宁德时代", sentiment=0.0, post_count=8,
                bullish=3, bearish=3, neutral=2, heat=80.0,
            ),
            make_stat(
                code="000001", name="平安银行", sentiment=0.2, post_count=6,
                bullish=4, bearish=1, neutral=1, heat=80.0, trend=0.30,
            ),
        ]
        crowded_report = make_report(stocks, emotion_index=80.0)
        contrarian_report = make_report(
            [make_stat(sentiment=0.3, post_count=4, bullish=2, bearish=1, neutral=1)],
            emotion_index=20.0,
        )

        all_signals = generate_signals(crowded_report) + generate_signals(contrarian_report)
        assert all_signals

        for item in all_signals:
            assert item.reason.strip()
            assert item.risk.strip()
            combined = item.reason + item.risk
            for word in FORBIDDEN_WORDS:
                assert word not in combined
            assert 0.05 <= item.confidence <= 0.95
            assert 0.0 <= item.score <= 100.0
            assert item.action in {"关注", "观察", "规避", "反向警惕"}

    def test_evidence_uses_first_two_items(self):
        evidence = [
            StockEvidence(
                post_id="p1", tid="t1", floor=0, excerpt="证据一",
                sentiment=0.6, label=STRONG_BULLISH,
            ),
            StockEvidence(
                post_id="p2", tid="t1", floor=1, excerpt="证据二",
                sentiment=0.4, label=STRONG_BULLISH,
            ),
            StockEvidence(
                post_id="p3", tid="t2", floor=2, excerpt="证据三",
                sentiment=-0.2, label=STRONG_BEARISH,
            ),
        ]
        stock = make_stat(
            sentiment=0.5, post_count=10, bullish=7, bearish=1, neutral=2,
            evidence=evidence,
        )
        signals = generate_signals(make_report([stock], emotion_index=60.0))

        assert len(signals) == 1
        assert signals[0].evidence == ["证据一", "证据二"]
        assert signals[0].mentions == 10

    def test_empty_report_returns_empty_list(self):
        assert generate_signals(make_report([])) == []

    def test_signal_fields_copied_from_stock(self):
        stock = make_stat(
            sentiment=0.5, post_count=10, bullish=7, bearish=1, neutral=2,
            heat=66.6, mentions=14,
        )
        signal = generate_signals(make_report([stock], emotion_index=60.0))[0]

        assert signal.stock_code == "600519"
        assert signal.stock_name == "贵州茅台"
        assert signal.market == "SH"
        assert signal.mentions == 14
        assert signal.sentiment == pytest.approx(0.5)
        assert signal.heat == pytest.approx(66.6)
