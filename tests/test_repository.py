"""存储层单元测试（临时 SQLite，不访问网络）。"""
from datetime import datetime, timedelta

import pytest

from src.contracts import (
    BoardReport,
    MarketSummary,
    PostAnalysis,
    PostData,
    SentimentScore,
    SignalItem,
    StockEvidence,
    StockStat,
    ThreadInfo,
)
from src.store.repository import Repository


@pytest.fixture
def repo(tmp_path):
    return Repository(str(tmp_path / "test.db"))


def _thread(tid: str = "100", hours_ago: int = 1) -> ThreadInfo:
    return ThreadInfo(
        tid=tid,
        title=f"主题 {tid}",
        author="牛头人",
        author_uid="1",
        reply_count=12,
        last_post_at=datetime.now() - timedelta(hours=hours_ago),
        stid="47206901",
        url=f"https://bbs.nga.cn/read.php?tid={tid}",
    )


def _analysis(pid: str = "p1", code: str = "600519", score: float = 0.6) -> PostAnalysis:
    post = PostData(
        post_id=pid,
        tid="100",
        floor=1,
        author="韭菜甲",
        author_uid="2",
        content="茅台 600519 继续拿住",
        timestamp=datetime.now(),
    )
    sentiment = SentimentScore(label="bullish", score=score, confidence=0.8, engine="lexicon")
    return PostAnalysis(
        post=post,
        sentiment=sentiment,
        stocks=[code],
        stock_mentions={code: 2},
        stock_names={code: "贵州茅台"},
    )


def _report() -> BoardReport:
    generated = datetime.now()
    summary = MarketSummary(
        stid="47206901",
        generated_at=generated,
        total_threads=3,
        total_posts=100,
        analyzed_posts=80,
        unique_authors=42,
        emotion_index=66.6,
        greed_fear="贪婪",
        avg_sentiment=0.23,
        dispersion=0.31,
        bullish_ratio=0.55,
        bearish_ratio=0.2,
        neutral_ratio=0.25,
        sentiment_distribution={"bullish": 30, "neutral": 40, "bearish": 10},
        hot_keywords=[{"word": "降准", "count": 5}],
        notes=["样本偏小"],
    )
    stock = StockStat(
        code="600519",
        name="贵州茅台",
        market="SH",
        mentions=10,
        post_count=8,
        thread_count=2,
        unique_authors=6,
        main_post_count=1,
        bullish_posts=5,
        bearish_posts=1,
        neutral_posts=2,
        sentiment=0.42,
        sentiment_confidence=0.7,
        heat=81.5,
        score=74.2,
        rank=1,
        trend=0.12,
        first_seen_at=generated - timedelta(days=2),
        last_seen_at=generated,
        threads=["100", "101"],
        evidence=[
            StockEvidence(
                post_id="p1",
                tid="100",
                floor=1,
                excerpt="茅台继续拿住",
                sentiment=0.6,
                label="bullish",
                author="韭菜甲",
                timestamp=generated,
            )
        ],
    )
    signal = SignalItem(
        stock_code="600519",
        stock_name="贵州茅台",
        market="SH",
        action="关注",
        signal_type="consensus_bullish",
        score=78.0,
        confidence=0.66,
        reason="8 帖提及，看多占比 62%",
        risk="样本仍偏小",
        mentions=10,
        sentiment=0.42,
        heat=81.5,
        evidence=["100#1 韭菜甲：茅台继续拿住"],
    )
    return BoardReport(
        stid="47206901",
        generated_at=generated,
        summary=summary,
        stocks=[stock],
        signals=[signal],
        threads=[_thread("100"), _thread("101", 2)],
        meta={"engine": "lexicon", "post_count": 100},
    )


class TestRepository:
    def test_save_and_latest_report_roundtrip(self, repo):
        report = _report()
        snapshot_id = repo.save_report(report)
        assert snapshot_id > 0

        loaded = repo.latest_report("47206901")
        assert loaded is not None
        assert loaded.stid == "47206901"
        assert loaded.summary.emotion_index == pytest.approx(66.6)
        assert loaded.summary.sentiment_distribution["bullish"] == 30
        assert len(loaded.stocks) == 1
        stock = loaded.stocks[0]
        assert stock.code == "600519"
        assert stock.mentions == 10
        assert stock.threads == ["100", "101"]
        assert stock.evidence[0].excerpt == "茅台继续拿住"
        assert loaded.signals[0].action == "关注"
        assert loaded.signals[0].confidence == pytest.approx(0.66)
        assert len(loaded.threads) == 2

    def test_empty_repo_returns_none(self, repo):
        assert repo.latest_report("47206901") is None
        assert repo.previous_heat("47206901") == {}
        assert repo.list_signals("47206901") == []
        assert repo.history("47206901") == []

    def test_previous_heat_and_trend_input(self, repo):
        repo.save_report(_report())
        heat = repo.previous_heat("47206901")
        assert heat == {"600519": pytest.approx(81.5)}

    def test_history(self, repo):
        repo.save_report(_report())
        history = repo.history("47206901", days=7)
        assert len(history) == 1
        assert history[0]["emotion_index"] == pytest.approx(66.6)
        assert isinstance(history[0]["generated_at"], datetime)

    def test_threads_and_posts(self, repo):
        repo.save_threads([_thread("100")])
        threads = repo.list_threads("47206901")
        assert len(threads) == 1
        assert threads[0].title == "主题 100"

        repo.save_posts([_analysis()])
        posts = repo.thread_posts("100")
        assert len(posts) == 1
        assert posts[0].post_id == "p1"
        assert posts[0].content.startswith("茅台")

    def test_save_posts_upsert_no_duplicates(self, repo):
        repo.save_posts([_analysis(score=0.2)])
        repo.save_posts([_analysis(score=0.9)])
        posts = repo.thread_posts("100")
        assert len(posts) == 1
        stats = repo.stats()
        assert stats["posts"] == 1
        assert stats["mentions"] == 1

    def test_latest_report_prefers_newest(self, repo):
        older = _report()
        older.generated_at = datetime.now() - timedelta(hours=2)
        older.summary.emotion_index = 30.0
        repo.save_report(older)

        newer = _report()
        newer.generated_at = datetime.now()
        newer.summary.emotion_index = 70.0
        repo.save_report(newer)

        loaded = repo.latest_report("47206901")
        assert loaded.summary.emotion_index == pytest.approx(70.0)
        assert len(repo.history("47206901", days=1)) == 2

    def test_available_stids_and_stats(self, repo):
        repo.save_report(_report())
        assert repo.available_stids() == ["47206901"]
        stats = repo.stats()
        assert stats["threads"] == 2
        assert stats["snapshots"] == 1
        assert stats["signals"] == 1

    def test_delete_snapshot(self, repo):
        snapshot_id = repo.save_report(_report())
        assert repo.delete_snapshot(snapshot_id) is True
        assert repo.latest_report("47206901") is None
        assert repo.delete_snapshot(9999) is False


def test_snapshot_threads_only_returns_current_run(repo):
    repo.save_threads([_thread("999", hours_ago=2)])
    repo.save_report(_report())
    loaded = repo.latest_report("47206901")
    assert [t.tid for t in loaded.threads] == ["100", "101"]


def test_thread_posts_newest_first(repo):
    repo.save_posts([_analysis("p1", score=0.2)])
    older = _analysis("p2", score=0.3)
    older.post.floor = 2
    repo.save_posts([older])
    posts = repo.thread_posts("100")
    assert [p.post_id for p in posts] == ["p2", "p1"]
