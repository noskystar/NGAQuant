"""端到端流水线测试：假爬虫 + 真情感/股票/聚合/存储（完全离线）。"""
from datetime import datetime, timedelta

import pytest

import src.pipeline as pipeline
from src.contracts import PostData, ThreadInfo
from src.pipeline import AnalysisOptions, build_analyses, run_analysis
from src.store.repository import Repository


class FakeCrawler:
    """替换 NGACrawler，返回构造好的主题与楼层。"""

    def __init__(self, cookie=None):
        self.cookie = cookie
        self.threads = _threads()
        self.posts = _posts()

    def check_login(self):
        return True, "fake login ok"

    def get_full_thread(self, tid, max_pages=None, max_hours=0):
        return [p for p in self.posts if p.tid == str(tid)]

    def fetch_board(self, stid=None, list_pages=1, max_threads=None, thread_pages=3, max_hours=0, progress=None):
        if progress:
            for index, thread in enumerate(self.threads, 1):
                progress(index, len(self.threads), thread.title)
        return self.threads, self.posts


def _threads():
    return [
        ThreadInfo(tid="100", title="宁德时代还能拿吗", author="牛头人", author_uid="1",
                   reply_count=20, last_post_at=datetime.now() - timedelta(hours=1), stid="47206901"),
        ThreadInfo(tid="101", title="茅台是不是见底了", author="韭菜甲", author_uid="2",
                   reply_count=15, last_post_at=datetime.now() - timedelta(hours=2), stid="47206901"),
    ]


def _post(pid, tid, floor, content):
    return PostData(post_id=pid, tid=tid, floor=floor, author=f"u{floor}", author_uid=str(floor),
                    content=content, timestamp=datetime.now() - timedelta(minutes=floor),
                    is_main_post=(floor == 0))


def _posts():
    return [
        _post("p1", "100", 0, "宁德时代 300750 今天放量突破，涨停，我加仓了，继续看好。"),
        _post("p2", "100", 1, "300750 宁德时代 真龙头，新能源反转，梭哈。"),
        _post("p3", "100", 2, "宁德时代 我看多，主升浪，别下车。"),
        _post("p4", "100", 3, "300750 这波能到新高，利好不断，买入。"),
        _post("p5", "101", 0, "贵州茅台 600519 跌停了，感觉还要跌，割肉跑路。"),
        _post("p6", "101", 1, "600519 茅台 别接，趋势坏了，看空。"),
        _post("p7", "101", 2, "茅台 600519 有点超跌，但不敢抄底。"),
        _post("p8", "101", 3, "600519 长期还是好公司，短期观望。"),
    ]


@pytest.fixture
def fake_crawler(monkeypatch):
    monkeypatch.setattr(pipeline, "NGACrawler", FakeCrawler)


def test_build_analyses_matches_stocks_and_sentiment():
    from src.analyzer.sentiment import SentimentEngine
    from src.analyzer.stock_catalog import StockCatalog

    analyses = build_analyses(_posts(), SentimentEngine(), StockCatalog.load())
    assert len(analyses) == len(_posts())
    codes = {code for item in analyses for code in item.stocks}
    assert "300750" in codes
    assert "600519" in codes
    by_key = {(item.post.tid, item.post.floor): item for item in analyses}
    assert by_key[("100", 0)].sentiment.score > 0
    assert by_key[("101", 0)].sentiment.score < 0


def test_run_analysis_end_to_end(fake_crawler, tmp_path):
    repo = Repository(str(tmp_path / "pipeline.db"))
    options = AnalysisOptions(stid="47206901", max_hours=72, min_post_count=1)
    stages = []

    report = run_analysis(
        options,
        progress=lambda stage, done, total, msg: stages.append(stage),
        repo=repo,
    )

    assert report.stid == "47206901"
    assert report.summary.analyzed_posts == len(_posts())
    assert report.summary.total_threads == len(_threads())
    assert report.stocks
    codes = [s.code for s in report.stocks]
    assert "300750" in codes
    assert "600519" in codes
    assert report.meta["snapshot_id"] > 0
    assert "done" in stages

    saved = repo.latest_report("47206901")
    assert saved is not None
    assert saved.summary.analyzed_posts == len(_posts())
    assert [s.code for s in saved.stocks] == codes
    assert repo.thread_posts("100")


def test_run_analysis_single_tid(fake_crawler, tmp_path):
    repo = Repository(str(tmp_path / "single.db"))
    options = AnalysisOptions(stid="47206901", tid="100", max_hours=72)
    report = run_analysis(options, repo=repo)
    assert report.summary.total_threads == 1
    assert {s.code for s in report.stocks} >= {"300750"}
    assert report.threads[0].tid == "100"


def test_run_analysis_without_saving(fake_crawler):
    options = AnalysisOptions(stid="47206901", save=False)
    report = run_analysis(options)
    assert report.summary.analyzed_posts > 0
    assert "snapshot_id" not in report.meta


def test_run_analysis_auth_failure(monkeypatch):
    class AuthFailCrawler(FakeCrawler):
        def check_login(self):
            return False, "Cookie 失效"

    monkeypatch.setattr(pipeline, "NGACrawler", AuthFailCrawler)
    with pytest.raises(pipeline.NGAError):
        run_analysis(AnalysisOptions(stid="47206901", save=False), repo=Repository(":memory:"))


def test_ai_recap_post_is_skipped():
    from src.analyzer.sentiment import SentimentEngine
    from src.analyzer.stock_catalog import StockCatalog

    posts = [
        _post("ai1", "100", 5, "我是AI助手小芸，以下是2026年12月11日复盘：600519 300750 000001 002594 看好。"),
        _post("ai2", "100", 6, "正常散户：宁德时代 300750 今天很强，继续拿。"),
    ]
    analyses = build_analyses(posts, SentimentEngine(), StockCatalog.load())
    assert len(analyses) == 1
    assert analyses[0].post.post_id == "ai2"


def test_list_post_not_attributed_to_stocks():
    from src.analyzer.sentiment import SentimentEngine
    from src.analyzer.stock_catalog import StockCatalog

    text = "复盘清单：" + " ".join([
        "600519", "300750", "000001", "002594", "601318", "600036",
        "601988", "000858", "002304", "600900", "000333", "600887",
    ])
    analyses = build_analyses([_post("list1", "100", 7, text)], SentimentEngine(), StockCatalog.load())
    assert len(analyses) == 1
    assert analyses[0].stocks == []


def test_duplicate_long_post_deduped():
    from src.analyzer.sentiment import SentimentEngine
    from src.analyzer.stock_catalog import StockCatalog

    text = "周末复盘：" + "看好内需和国产替代，注意控制仓位。" * 10 + " 600519 300750"
    posts = [_post("dup1", "100", 8, text), _post("dup2", "101", 9, text)]
    analyses = build_analyses(posts, SentimentEngine(), StockCatalog.load())
    assert len(analyses) == 1


def test_compute_thread_weights_scales_with_replies():
    from src.contracts import ThreadInfo
    from src.pipeline import compute_thread_weights

    threads = [
        ThreadInfo(tid="a", title="a", reply_count=0),
        ThreadInfo(tid="b", title="b", reply_count=100),
        ThreadInfo(tid="c", title="c", reply_count=10000),
    ]
    meta = compute_thread_weights(threads)
    assert meta["a"][1] == 1.0
    assert meta["c"][1] == 1.5
    assert meta["a"][1] < meta["b"][1] < meta["c"][1]


def test_build_analyses_sets_thread_metadata():
    from src.analyzer.sentiment import SentimentEngine
    from src.analyzer.stock_catalog import StockCatalog

    posts = [_post("p1", "100", 0, "宁德时代 300750 涨停，加仓。")]
    analyses = build_analyses(
        posts,
        SentimentEngine(),
        StockCatalog.load(),
        thread_meta={"100": (12345, 1.5)},
    )
    assert analyses[0].thread_reply_count == 12345
    assert analyses[0].thread_weight == 1.5


def test_aggregator_applies_thread_weight():
    from src.analyzer.aggregator import BoardAggregator
    from src.contracts import PostAnalysis, PostData, SentimentScore

    def analysis(pid, score, weight):
        return PostAnalysis(
            post=PostData(post_id=pid, tid="100", floor=1, author="a", content="x"),
            sentiment=SentimentScore(label="neutral", score=score, confidence=1.0),
            stocks=["600519"],
            stock_mentions={"600519": 1},
            stock_names={"600519": "贵州茅台"},
            thread_weight=weight,
        )

    # 低权重看空 -1.0，高权重看多 +1.0；加权后应为正
    report = BoardAggregator(min_post_count=1).aggregate(
        "47206901", [analysis("p1", -1.0, 1.0), analysis("p2", 1.0, 1.5)]
    )
    stock = next(s for s in report.stocks if s.code == "600519")
    assert stock.sentiment > 0
