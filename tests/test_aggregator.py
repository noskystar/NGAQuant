"""BoardAggregator 离线单元测试。

全部数据在内存中构造，不访问网络、数据库或文件系统。
"""
from datetime import datetime, timedelta

import pytest

from src.analyzer.aggregator import BoardAggregator
from src.contracts import (
    NEUTRAL,
    PostAnalysis,
    PostData,
    SentimentScore,
    ThreadInfo,
    label_from_score,
)

STID = "47206901"
BASE_TIME = datetime(2026, 1, 5, 9, 30, 0)

NAMES = {
    "600519": "贵州茅台",
    "002594": "比亚迪",
    "300750": "宁德时代",
    "000001": "平安银行",
    "601318": "中国平安",
    "000002": "万科A",
}

LONG_CONTENT = "茅台长期逻辑不变，继续看好。" * 30


def make_analysis(
    code: str,
    *,
    score: float = 0.0,
    confidence: float = 0.5,
    tid: str = "t1",
    floor: int = 1,
    author: str = "alice",
    is_main: bool = False,
    ts: datetime | None = None,
    mentions: int = 1,
    content: str = "",
    name: str | None = None,
) -> PostAnalysis:
    """构造一条 PostAnalysis 测试夹具。"""
    post = PostData(
        post_id=f"{tid}-{floor}-{code}",
        tid=tid,
        floor=floor,
        author=author,
        content=content,
        timestamp=ts,
        is_main_post=is_main,
    )
    sentiment = SentimentScore(
        label=label_from_score(score),
        score=score,
        confidence=confidence,
    )
    return PostAnalysis(
        post=post,
        sentiment=sentiment,
        stocks=[code],
        stock_mentions={code: mentions},
        stock_names={code: name if name is not None else NAMES.get(code, code)},
    )


def build_dataset() -> list[PostAnalysis]:
    """14 条帖子，覆盖 6 只股票、不同作者/时间/主楼/情绪。"""
    return [
        make_analysis(
            "600519", score=0.8, confidence=0.9, tid="t1", floor=0,
            author="alice", is_main=True, ts=BASE_TIME, mentions=2,
            content=LONG_CONTENT,
        ),
        make_analysis(
            "600519", score=0.6, confidence=0.8, tid="t1", floor=1,
            author="bob", ts=BASE_TIME + timedelta(minutes=5),
            content="茅台走势很强",
        ),
        make_analysis(
            "600519", score=0.4, confidence=0.5, tid="t2", floor=0,
            author="carol", is_main=True, ts=BASE_TIME + timedelta(minutes=10),
            content="继续持有",
        ),
        make_analysis(
            "600519", score=-0.3, confidence=0.6, tid="t2", floor=2,
            author="alice", ts=BASE_TIME + timedelta(minutes=15), mentions=3,
            content="短期有回调风险",
        ),
        make_analysis(
            "600519", score=0.0, confidence=0.2, tid="t2", floor=3,
            author="alice", ts=None, content="再看看",
        ),
        make_analysis(
            "002594", score=0.5, confidence=0.7, tid="t2", floor=4,
            author="alice", ts=BASE_TIME + timedelta(minutes=20),
            content="比亚迪销量不错",
        ),
        make_analysis(
            "002594", score=0.7, confidence=0.6, tid="t3", floor=0,
            author="dave", is_main=True,
            ts=BASE_TIME + timedelta(minutes=25), content="新能源车景气",
        ),
        make_analysis(
            "002594", score=-0.4, confidence=0.5, tid="t3", floor=1,
            author="dave", ts=BASE_TIME + timedelta(minutes=30), content="竞争激烈",
        ),
        make_analysis(
            "300750", score=0.4, confidence=0.5, tid="t3", floor=2,
            author="bob", ts=BASE_TIME + timedelta(minutes=35),
            content="宁德时代订单饱满",
        ),
        make_analysis(
            "300750", score=0.0, confidence=0.3, tid="t4", floor=0,
            author="carol", ts=BASE_TIME + timedelta(minutes=40), content="估值合理",
        ),
        make_analysis(
            "000001", score=-0.6, confidence=0.8, tid="t4", floor=1,
            author="erin", ts=BASE_TIME + timedelta(minutes=45), mentions=2,
            content="银行板块承压",
        ),
        make_analysis(
            "601318", score=0.0, confidence=0.1, tid="t5", floor=0,
            author="frank", ts=BASE_TIME + timedelta(minutes=50), content="保险股观察",
        ),
        make_analysis(
            "000002", score=-0.5, confidence=0.7, tid="t5", floor=1,
            author="alice", ts=BASE_TIME + timedelta(minutes=55), content="地产还是弱",
        ),
        make_analysis(
            "000002", score=-0.2, confidence=0.4, tid="t5", floor=2,
            author="bob", ts=BASE_TIME + timedelta(minutes=60), content="等政策",
        ),
    ]


class TestBoardAggregator:
    @pytest.fixture(autouse=True)
    def report(self):
        self.analyses = build_dataset()
        self.report = BoardAggregator().aggregate(
            STID, self.analyses, generated_at=BASE_TIME
        )
        self.by_code = {stat.code: stat for stat in self.report.stocks}

    def test_stock_statistics(self):
        """帖子数、作者、主题、主楼与多空计数。"""
        stat = self.by_code["600519"]

        assert stat.mentions == 8  # 2 + 1 + 1 + 3 + 1
        assert stat.post_count == 5
        assert stat.unique_authors == 3
        assert stat.thread_count == 2
        assert stat.main_post_count == 2
        assert stat.bullish_posts == 3
        assert stat.bearish_posts == 1
        assert stat.neutral_posts == 1
        assert stat.threads == ["t1", "t2"]

        # None 时间戳被忽略：第 5 条帖子没有时间。
        assert stat.first_seen_at == BASE_TIME
        assert stat.last_seen_at == BASE_TIME + timedelta(minutes=15)

    def test_mentions_accumulate_across_posts(self):
        """stock_mentions 跨帖子累加。"""
        assert self.by_code["002594"].mentions == 3
        assert self.by_code["000001"].mentions == 2
        assert self.by_code["300750"].mentions == 2

    def test_heat_monotonic_by_activity(self):
        """讨论越活跃，热度越高（同一批次内）。"""
        heat_600519 = self.by_code["600519"].heat
        heat_002594 = self.by_code["002594"].heat
        heat_300750 = self.by_code["300750"].heat
        heat_000001 = self.by_code["000001"].heat

        assert heat_600519 == pytest.approx(100.0)
        assert heat_600519 > heat_002594 > heat_300750 > heat_000001
        assert all(0.0 <= stat.heat <= 100.0 for stat in self.report.stocks)

    def test_score_formula_and_ranking(self):
        """score 公式、降序排序与 1 起始的 rank。"""
        for stat in self.report.stocks:
            expected = round(
                0.5 * stat.heat + 0.5 * ((stat.sentiment + 1.0) / 2.0 * 100.0), 2
            )
            assert stat.score == pytest.approx(expected, abs=0.01)

        scores = [stat.score for stat in self.report.stocks]
        assert scores == sorted(scores, reverse=True)
        assert [stat.rank for stat in self.report.stocks] == list(
            range(1, len(self.report.stocks) + 1)
        )
        assert self.report.stocks[0].code == "600519"

    def test_weighted_sentiment_and_confidence(self):
        """主楼 1.5 倍权重 + confidence 下限 0.1 的加权公式。"""
        analyses = [
            make_analysis(
                "600519", score=0.8, confidence=0.8, tid="t1", floor=0,
                author="alice", is_main=True, ts=BASE_TIME,
            ),
            make_analysis(
                "600519", score=-0.4, confidence=0.4, tid="t1", floor=1,
                author="bob", ts=BASE_TIME + timedelta(minutes=1),
            ),
        ]
        report = BoardAggregator().aggregate(STID, analyses, generated_at=BASE_TIME)
        stat = report.stocks[0]

        # w1 = 0.8 * 1.5 = 1.2, w2 = 0.4
        assert stat.sentiment == pytest.approx((1.2 * 0.8 + 0.4 * -0.4) / 1.6)
        assert stat.sentiment == pytest.approx(0.5)
        assert stat.sentiment_confidence == pytest.approx((1.2 * 0.8 + 0.4 * 0.4) / 1.6)
        assert stat.sentiment_confidence == pytest.approx(0.7)

    def test_evidence_top_three_and_truncation(self):
        """证据取 abs(score)*confidence 前 3，excerpt 最多 120 字。"""
        evidence = self.by_code["600519"].evidence

        assert len(evidence) == 3
        assert all(len(item.excerpt) <= 120 for item in evidence)
        assert len(evidence[0].excerpt) == 120
        assert evidence[0].excerpt.startswith("茅台长期逻辑不变")
        assert evidence[0].tid == "t1"
        assert evidence[0].floor == 0
        assert evidence[0].author == "alice"
        assert evidence[0].timestamp == BASE_TIME
        # 强度排序：0.8*0.9 > 0.6*0.8 > 0.4*0.5 > 0.3*0.6
        assert evidence[1].excerpt.startswith("茅台走势很强")
        assert evidence[2].excerpt.startswith("继续持有")

    def test_trend_sign_and_default(self):
        """trend 对上升/下降/无历史分别给出正/负/0。"""
        heat = {stat.code: stat.heat for stat in self.report.stocks}
        previous = {
            "600519": heat["600519"] - 10.0,
            "002594": heat["002594"] + 10.0,
        }
        report = BoardAggregator(previous_heat=previous).aggregate(
            STID, build_dataset(), generated_at=BASE_TIME
        )
        by_code = {stat.code: stat for stat in report.stocks}

        assert by_code["600519"].trend == pytest.approx(0.1)
        assert by_code["002594"].trend == pytest.approx(-0.1)
        assert by_code["300750"].trend == 0.0
        assert all(-1.0 <= stat.trend <= 1.0 for stat in report.stocks)

    def test_min_post_count_filters_noise(self):
        """min_post_count=2 只保留至少两条帖子的股票。"""
        report = BoardAggregator(min_post_count=2).aggregate(
            STID, build_dataset(), generated_at=BASE_TIME
        )
        codes = {stat.code for stat in report.stocks}

        assert codes == {"600519", "002594", "300750", "000002"}
        assert all(stat.post_count >= 2 for stat in report.stocks)
        # 板块概览仍基于全部 14 条帖子。
        assert report.summary.analyzed_posts == 14

    def test_duplicate_codes_in_one_post_counted_once(self):
        """同一帖内重复代码只计一次 post_count，mentions 仍按映射累加。"""
        post = PostData(post_id="t1-0", tid="t1", floor=0, author="alice")
        analysis = PostAnalysis(
            post=post,
            sentiment=SentimentScore(label=NEUTRAL, score=0.0, confidence=0.5),
            stocks=["600519", "600519", "002594"],
            stock_mentions={"600519": 3, "002594": 2},
            stock_names={"600519": "贵州茅台", "002594": "比亚迪"},
        )
        report = BoardAggregator().aggregate(STID, [analysis], generated_at=BASE_TIME)
        by_code = {stat.code: stat for stat in report.stocks}

        assert by_code["600519"].post_count == 1
        assert by_code["600519"].mentions == 3
        assert by_code["002594"].post_count == 1
        assert by_code["002594"].mentions == 2

    def test_stocks_list_is_authoritative(self):
        """stocks 是权威集合，stock_names 里的其它代码不应凭空产生个股。"""
        post = PostData(post_id="t1-0", tid="t1", floor=0, author="alice")
        analysis = PostAnalysis(
            post=post,
            sentiment=SentimentScore(label=NEUTRAL, score=0.0, confidence=0.5),
            stocks=["600519"],
            stock_mentions={"600519": 1},
            stock_names={"600519": "贵州茅台", "000001": "平安银行"},
        )
        report = BoardAggregator().aggregate(STID, [analysis], generated_at=BASE_TIME)

        assert [stat.code for stat in report.stocks] == ["600519"]

    def test_threads_argument_and_total_threads(self):
        """传入的主题列表按 tid 去重；有帖子时以帖子主题数为准。"""
        threads = [
            ThreadInfo(tid="t1", title="主题一", stid=STID),
            ThreadInfo(tid="t1", title="重复主题", stid=STID),
            ThreadInfo(tid="t9", title="主题九", stid=STID),
        ]
        report = BoardAggregator().aggregate(
            STID, build_dataset(), threads=threads, generated_at=BASE_TIME
        )

        assert [thread.tid for thread in report.threads] == ["t1", "t9"]
        assert report.summary.total_threads == 5

        empty_report = BoardAggregator().aggregate(
            STID, [], threads=threads, generated_at=BASE_TIME
        )
        assert empty_report.summary.total_threads == 2

    def test_sentiment_distribution_and_meta(self):
        """五档分布齐全，meta 字段按契约写入。"""
        distribution = self.report.summary.sentiment_distribution

        assert sum(distribution.values()) == 14
        assert distribution[NEUTRAL] == 3
        assert self.report.meta == {
            "analyzed_at": BASE_TIME.isoformat(),
            "post_count": 14,
            "unique_authors": 6,
            "engine_version": "v2",
            "stid": STID,
        }
        assert self.report.summary.unique_authors == 6
        assert self.report.summary.total_threads == 5
        assert 1 <= len(self.report.summary.notes) <= 3

    def test_hot_keywords_on_regular_dataset(self):
        """普通数据下热词提取不抛异常且不超过 10 条。"""
        keywords = self.report.summary.hot_keywords

        assert isinstance(keywords, list)
        assert len(keywords) <= 10
        for item in keywords:
            assert isinstance(item["word"], str)
            assert item["count"] >= 2


class TestBoardAggregatorEdgeCases:
    def test_empty_input_returns_valid_report(self):
        report = BoardAggregator().aggregate(STID, [], generated_at=BASE_TIME)
        summary = report.summary

        assert report.stid == STID
        assert report.stocks == []
        assert report.signals == []
        assert summary.total_posts == 0
        assert summary.analyzed_posts == 0
        assert summary.unique_authors == 0
        assert summary.total_threads == 0
        assert summary.bullish_ratio == 0.0
        assert summary.bearish_ratio == 0.0
        assert summary.neutral_ratio == 0.0
        assert summary.emotion_index == 50.0
        assert summary.greed_fear == "中性"
        assert summary.dispersion == 0.0
        assert summary.hot_keywords == []
        assert summary.notes
        assert "无" in summary.notes[0]
        assert report.meta["post_count"] == 0

    def test_all_neutral_emotion_index_near_fifty(self):
        """全部中性时情绪指数应接近 50。"""
        analyses = [
            make_analysis(
                code, score=0.0, confidence=0.5, tid=f"t{i}", floor=0,
                author=f"user{i}", ts=BASE_TIME + timedelta(minutes=i),
            )
            for i, code in enumerate(["600519", "002594", "300750", "000001", "601318"])
        ]
        summary = BoardAggregator().aggregate(
            STID, analyses, generated_at=BASE_TIME
        ).summary

        assert summary.emotion_index == pytest.approx(50.0, abs=0.01)
        assert summary.greed_fear == "中性"
        assert summary.neutral_ratio == pytest.approx(1.0)
        assert summary.dispersion == 0.0

    def test_extreme_bullish_and_bearish_emotion(self):
        """极度看多 >70，极度看空 <30。"""
        bullish = [
            make_analysis(
                "600519", score=0.9, confidence=0.8, tid=f"t{i}", floor=i,
                author=f"u{i}", ts=BASE_TIME + timedelta(minutes=i),
            )
            for i in range(8)
        ]
        bearish = [
            make_analysis(
                "600519", score=-0.9, confidence=0.8, tid=f"t{i}", floor=i,
                author=f"u{i}", ts=BASE_TIME + timedelta(minutes=i),
            )
            for i in range(8)
        ]

        bull_summary = BoardAggregator().aggregate(
            STID, bullish, generated_at=BASE_TIME
        ).summary
        bear_summary = BoardAggregator().aggregate(
            STID, bearish, generated_at=BASE_TIME
        ).summary

        assert bull_summary.emotion_index > 70
        assert bull_summary.greed_fear in {"贪婪", "极度贪婪"}
        assert bear_summary.emotion_index < 30
        assert bear_summary.greed_fear in {"极度恐惧", "恐惧"}

    def test_hot_keywords_frequency_and_limit(self):
        """重复出现的中文短语能被提取，最多 10 条。"""
        content = "新能源车产业链景气度持续提升。" * 5
        analyses = [
            make_analysis(
                "300750", score=0.3, confidence=0.6, tid=f"t{i}", floor=i,
                author=f"u{i}", ts=BASE_TIME + timedelta(minutes=i),
                content=content,
            )
            for i in range(3)
        ]
        keywords = BoardAggregator().aggregate(
            STID, analyses, generated_at=BASE_TIME
        ).summary.hot_keywords

        assert 0 < len(keywords) <= 10
        assert all(item["count"] >= 2 for item in keywords)
        assert any("新能源" in item["word"] for item in keywords)

    def test_hot_keywords_with_varied_context(self):
        """上下文多样时优先保留真实词片段，而不是跨词边界的拼接。"""
        texts = [
            "新能源车产业链景气度持续提升，订单饱满。",
            "我看好新能源车产业链，景气度不错。",
            "新能源车产业链的景气度持续提升，值得关注。",
        ]
        analyses = []
        for i, text in enumerate(texts * 3):
            analyses.append(
                make_analysis(
                    "300750", score=0.4, confidence=0.7, tid=f"t{i % 3}",
                    floor=i, author=f"u{i}", ts=BASE_TIME + timedelta(minutes=i),
                    content=text,
                )
            )
        keywords = BoardAggregator().aggregate(
            STID, analyses, generated_at=BASE_TIME
        ).summary.hot_keywords
        words = {item["word"] for item in keywords}

        assert 0 < len(words) <= 10
        assert any("新能源" in word for word in words)
        assert any("产业链" in word for word in words)
        assert any("景气度" in word for word in words)

    def test_short_text_has_no_hot_keywords(self):
        """文本过短时热词返回空列表。"""
        analyses = [make_analysis("600519", content="好", tid="t1", floor=0)]
        summary = BoardAggregator().aggregate(
            STID, analyses, generated_at=BASE_TIME
        ).summary

        assert summary.hot_keywords == []
