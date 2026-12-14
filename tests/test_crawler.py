"""爬虫单元测试（离线，全部使用 fixture）。"""
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import requests

from src.crawler.nga_client import (
    NGAAuthError,
    NGACrawler,
    NGAParseError,
    NGAPost,
    _parse_datetime,
    _strip_bbcode,
    filter_posts_by_hours,
)
from src.contracts import PostData

FIXTURES = Path(__file__).parent / "fixtures"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _response(text: str, status: int = 200) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = text.encode("utf-8")
    response.encoding = "utf-8"
    return response


@pytest.fixture
def crawler() -> NGACrawler:
    return NGACrawler(
        cookie="ngaPassportUid=123456; ngaPassportCid=abcdef",
        request_delay=0,
        timeout=5,
    )


def _post(floor: int, when: datetime = None, main: bool = False, tid: str = "1") -> PostData:
    return PostData(
        post_id=f"p{floor}",
        tid=tid,
        floor=floor,
        author="tester",
        author_uid="1",
        content=f"content {floor}",
        timestamp=when or datetime.now(),
        is_main_post=main,
    )


# ============================================================
# 基础工具
# ============================================================
class TestHelpers:
    def test_strip_bbcode_removes_quote_and_emoji(self):
        raw = "正文[quote]引用[/quote][s:ac:偷笑]继续[url=https://x.com]链接[/url]"
        cleaned = _strip_bbcode(raw)
        assert "引用" not in cleaned
        assert "偷笑" not in cleaned
        assert "正文" in cleaned
        assert "链接" in cleaned

    def test_parse_datetime_variants(self):
        assert _parse_datetime("2026-01-02 09:35").year == 2026
        assert _parse_datetime("2026-01-02 09:35:11").second == 11
        assert _parse_datetime(1767225600).year == 2026
        assert _parse_datetime(None) is None
        assert _parse_datetime("不是时间") is None

    def test_legacy_ngapost_positional(self):
        post = NGAPost("1_1", "author", "9", "content", None, 1, True)
        assert post.floor == 1
        assert post.is_main_post is True


# ============================================================
# 鉴权
# ============================================================
class TestAuth:
    def test_no_cookie_raises_with_instructions(self):
        crawler = NGACrawler(cookie="", request_delay=0)
        with pytest.raises(NGAAuthError) as exc:
            crawler.get_thread("1")
        assert "cli.py auth" in str(exc.value)

    def test_check_login_without_cookie(self):
        ok, message = NGACrawler(cookie="", request_delay=0).check_login()
        assert ok is False
        assert "Cookie" in message

    def test_403_page_raises_auth_error(self, monkeypatch):
        crawler = NGACrawler(cookie="ngaPassportUid=1; ngaPassportCid=x", request_delay=0)
        monkeypatch.setattr(crawler, "_http_get", lambda url: _response(_read("auth_403.html"), 403))
        with pytest.raises(NGAAuthError):
            crawler.get_thread("1")
        # 一次失败后熔断，避免继续打论坛
        with pytest.raises(NGAAuthError):
            crawler.get_thread("2")

    def test_check_login_success(self, monkeypatch):
        crawler = NGACrawler(cookie="ngaPassportUid=123456; ngaPassportCid=x", request_delay=0)
        monkeypatch.setattr(
            crawler,
            "_http_get",
            lambda url: _response(_read("thread_list_html.html")),
        )
        ok, message = crawler.check_login()
        assert ok is True
        assert "123456" in message


# ============================================================
# 解析
# ============================================================
class TestParsing:
    def test_parse_posts_json(self, crawler):
        posts = crawler._parse_posts_json(_read("read_json.json"), "45969483")
        assert len(posts) == 3
        main = [p for p in posts if p.is_main_post]
        assert len(main) == 1
        assert main[0].floor == 0
        assert main[0].author == "牛头人"
        assert "引用内容" not in main[0].content
        assert "300750" in main[0].content
        second = [p for p in posts if p.floor == 1][0]
        assert second.author == "韭菜甲"
        assert second.timestamp.strftime("%H:%M") == "09:35"
        assert "偷笑" not in second.content

    def test_parse_posts_html(self, crawler):
        posts = crawler._parse_posts_html(_read("read_html.html"), "45969483")
        assert len(posts) == 2
        assert posts[0].floor == 1
        assert posts[0].is_main_post
        assert "300750" in posts[0].content
        assert "引用" not in posts[0].content
        assert posts[1].author == "韭菜甲"
        assert posts[1].floor == 2

    def test_json_preferred_over_html(self, crawler, monkeypatch):
        monkeypatch.setattr(crawler, "_request", lambda url: _read("read_json.json"))
        posts = crawler.get_thread("45969483", 1)
        assert len(posts) == 3
        assert posts[0].is_main_post

    def test_html_fallback(self, crawler, monkeypatch):
        monkeypatch.setattr(crawler, "_request", lambda url: _read("read_html.html"))
        posts = crawler.get_thread("45969483", 1)
        assert len(posts) == 2

    def test_unparseable_page_raises(self, crawler, monkeypatch):
        monkeypatch.setattr(crawler, "_request", lambda url: "<html>完全不是帖子</html>")
        with pytest.raises(NGAParseError):
            crawler.get_thread("1", 1)

    def test_thread_list_json(self, crawler):
        threads = crawler._parse_thread_list_json(_read("thread_list_json.json"), "47206901")
        assert len(threads) == 3
        assert threads[0].tid == "45969483"
        assert threads[0].reply_count == 56
        assert threads[1].last_post_at.year == 2026

    def test_thread_list_html(self, crawler):
        threads = crawler._parse_thread_list_html(_read("thread_list_html.html"), "47206901")
        assert len(threads) == 3
        by_tid = {t.tid: t for t in threads}
        assert by_tid["45969483"].reply_count == 56
        assert by_tid["45969483"].author == "牛头人"
        assert by_tid["45969001"].last_post_at.strftime("%H:%M") == "10:00"

    def test_get_thread_list_sorted_desc(self, crawler, monkeypatch):
        monkeypatch.setattr(crawler, "_request", lambda url: _read("thread_list_json.json"))
        threads = crawler.get_thread_list("47206901", 1)
        # 45969001 的最后回复（2026-01-02 10:00）比 45969483（01-01 08:00）新
        assert [t.tid for t in threads] == ["45969001", "45969483", "45968000"]

    def test_page_count_patterns(self, crawler):
        assert crawler._extract_page_count(_read("read_html.html")) == 7
        assert crawler._extract_page_count(_read("thread_list_html.html")) == 3
        assert crawler._extract_page_count("没有分页") == 1


# ============================================================
# 抓取流程
# ============================================================
class TestFullThread:
    def test_backward_pages_and_main_post(self, crawler, monkeypatch):
        monkeypatch.setattr(crawler, "get_total_pages", lambda tid: 5)
        now = datetime.now()

        def fake_get_thread(tid, page):
            mapping = {
                5: [_post(50, now)],
                4: [_post(40, now - timedelta(hours=1))],
                1: [_post(0, now - timedelta(days=3), main=True)],
            }
            return mapping.get(page, [])

        monkeypatch.setattr(crawler, "get_thread", fake_get_thread)
        posts = crawler.get_full_thread("1", max_pages=2)

        assert crawler._page_cache == {}  # 已 mock，不应写缓存
        assert len(posts) == 3
        assert any(p.is_main_post for p in posts)
        assert [p.floor for p in posts] == [0, 50, 40] or [p.floor for p in posts] == [0, 40, 50]

    def test_max_hours_breaks_early(self, crawler, monkeypatch):
        monkeypatch.setattr(crawler, "get_total_pages", lambda tid: 5)
        now = datetime.now()
        called = []

        def fake_get_thread(tid, page):
            called.append(page)
            if page == 5:
                return [_post(50, now)]
            if page == 4:
                return [_post(40, now - timedelta(hours=100))]
            if page == 1:
                return [_post(0, now - timedelta(days=30), main=True)]
            return []

        monkeypatch.setattr(crawler, "get_thread", fake_get_thread)
        posts = crawler.get_full_thread("1", max_pages=None, max_hours=24)

        assert called == [5, 4, 1]  # 4 页超时后停止，但补抓主楼
        # 主楼（30 天前）同样被时间窗排除
        assert all(p.timestamp is None or p.timestamp >= now - timedelta(hours=24) for p in posts)
        assert not any(p.is_main_post for p in posts)

    def test_auto_mode_crawls_until_cutoff(self, crawler, monkeypatch):
        """max_pages=0 时从最后一页倒序，遇到整页超时就停。"""
        monkeypatch.setattr(crawler, "get_total_pages", lambda tid: 10)
        now = datetime.now()
        called = []

        def fake_get_thread(tid, page):
            called.append(page)
            return [_post(page, now if page == 10 else now - timedelta(hours=100))]

        monkeypatch.setattr(crawler, "get_thread", fake_get_thread)
        posts = crawler.get_full_thread("1", max_pages=0, max_hours=24, include_main_post=False)
        assert called == [10, 9]
        assert len(posts) == 1

    def test_auto_mode_includes_all_pages_within_window(self, crawler, monkeypatch):
        """4 页都在 72h 内时，应把第 1 页回复也拉到，而不是只拉最近 3 页。"""
        monkeypatch.setattr(crawler, "get_total_pages", lambda tid: 4)
        now = datetime.now()
        called = []

        def fake_get_thread(tid, page):
            called.append(page)
            return [_post(page, now)]

        monkeypatch.setattr(crawler, "get_thread", fake_get_thread)
        posts = crawler.get_full_thread("1", max_pages=0, max_hours=72, include_main_post=False)
        assert called == [4, 3, 2, 1]
        assert len(posts) == 4

    def test_auto_mode_respects_hard_limit(self, crawler, monkeypatch):
        """无时间边界时用 hard_page_limit 兜底，避免无限翻页。"""
        monkeypatch.setattr(crawler, "get_total_pages", lambda tid: 100)
        now = datetime.now()
        called = []

        def fake_get_thread(tid, page):
            called.append(page)
            return [_post(page, now)]

        monkeypatch.setattr(crawler, "get_thread", fake_get_thread)
        posts = crawler.get_full_thread(
            "1", max_pages=0, max_hours=72, include_main_post=False, hard_page_limit=3
        )
        assert called == [100, 99, 98]
        assert len(posts) == 3

    def test_none_timestamp_kept(self, crawler, monkeypatch):
        monkeypatch.setattr(crawler, "get_total_pages", lambda tid: 1)
        post = _post(1, None)
        post.is_main_post = False
        monkeypatch.setattr(crawler, "get_thread", lambda tid, page: [post])
        assert crawler.get_full_thread("1", max_hours=1) == [post]


class TestFetchBoard:
    def test_filter_and_limit(self, crawler, monkeypatch):
        now = datetime.now()
        threads = [
            type("T", (), {"tid": "1", "title": "新帖", "last_post_at": now - timedelta(hours=1)})(),
            type("T", (), {"tid": "2", "title": "旧帖", "last_post_at": now - timedelta(hours=100)})(),
            type("T", (), {"tid": "3", "title": "次新", "last_post_at": now - timedelta(hours=2)})(),
        ]
        monkeypatch.setattr(crawler, "get_thread_list", lambda stid, page: threads if page == 1 else [])
        monkeypatch.setattr(crawler, "get_full_thread", lambda tid, max_pages=3, max_hours=0: [_post(int(tid), now, tid=tid)])

        fetched, posts = crawler.fetch_board("47206901", list_pages=1, max_threads=1, max_hours=24)
        assert len(fetched) == 1
        assert fetched[0].tid == "1"
        assert len(posts) == 1

    def test_progress_callback(self, crawler, monkeypatch):
        now = datetime.now()
        threads = [type("T", (), {"tid": str(i), "title": f"t{i}", "last_post_at": now})() for i in range(3)]
        monkeypatch.setattr(crawler, "get_thread_list", lambda stid, page: threads if page == 1 else [])
        monkeypatch.setattr(crawler, "get_full_thread", lambda tid, max_pages=3, max_hours=0: [])
        seen = []
        crawler.fetch_board("47206901", progress=lambda i, total, title: seen.append((i, total)))
        assert seen == [(1, 3), (2, 3), (3, 3)]


class TestFilterPostsByHours:
    def test_none_timestamp_kept(self):
        now = datetime.now()
        posts = [
            NGAPost("1", "a", "1", "x", None, 1, False),
            NGAPost("2", "a", "1", "x", now, 2, False),
        ]
        assert len(filter_posts_by_hours(posts, 1)) == 2

    def test_mixed_posts(self):
        now = datetime.now()
        posts = [
            NGAPost("1", "a", "1", "x", now - timedelta(hours=3), 1, False),
            NGAPost("2", "a", "1", "x", now - timedelta(minutes=10), 2, False),
            NGAPost("3", "a", "1", "x", None, 3, False),
        ]
        result = filter_posts_by_hours(posts, 1)
        assert {p.floor for p in result} == {2, 3}


class TestLiveJsonSchema:
    """线上 NGA JSON 结构回归：{"data": {"__R": [...], "__T": {...}, "__U": {...}}}。"""

    def test_parse_posts_v2(self, crawler):
        posts = crawler._parse_posts_json(_read("read_json_v2.json"), "48086604")
        assert len(posts) == 2
        op = posts[0]
        assert op.post_id == "48086604_0"       # pid=0 必须用 tid_floor 兜底
        assert op.floor == 0 and op.is_main_post
        assert op.author == "技术美式"           # __U 映射
        assert "<br" not in op.content and "哭笑" not in op.content
        reply = posts[1]
        assert reply.post_id == "890622582"
        assert reply.floor == 1 and not reply.is_main_post
        assert reply.author == "韭菜甲"
        assert reply.likes == 7
        assert reply.timestamp.year == 2026

    def test_parse_thread_list_v2(self, crawler):
        threads = crawler._parse_thread_list_json(_read("thread_list_json_v2.json"), "47206901")
        # tid == stid 的分类伪主题应被过滤
        assert len(threads) == 1
        thread = threads[0]
        assert thread.tid == "48086604"
        assert thread.reply_count == 24
        assert thread.author == "技术美式"
        assert thread.last_post_at is not None and thread.last_post_at.year == 2026

    def test_get_thread_v2_json(self, crawler, monkeypatch):
        monkeypatch.setattr(crawler, "_request", lambda url: _read("read_json_v2.json"))
        posts = crawler.get_thread("48086604", 1)
        assert len(posts) == 2
        assert posts[0].is_main_post

    def test_get_thread_list_v2_json(self, crawler, monkeypatch):
        monkeypatch.setattr(crawler, "_request", lambda url: _read("thread_list_json_v2.json"))
        threads = crawler.get_thread_list("47206901", 1)
        assert [t.tid for t in threads] == ["48086604"]

    def test_strip_reply_prefix(self):
        cleaned = _strip_bbcode("Reply to Post by (2026-12-11 19:01) 正文内容还在")
        assert "Reply to Post" not in cleaned
        assert "正文内容还在" in cleaned


class TestBoardRanking:
    def test_high_replies_win_at_same_recency(self):
        from src.contracts import ThreadInfo

        now = datetime.now()
        threads = [
            ThreadInfo(tid="low", title="low", reply_count=1, last_post_at=now),
            ThreadInfo(tid="mid", title="mid", reply_count=100, last_post_at=now),
            ThreadInfo(tid="high", title="high", reply_count=10000, last_post_at=now),
        ]
        ranked = NGACrawler._rank_board_threads(threads, max_hours=72)
        assert [t.tid for t in ranked] == ["high", "mid", "low"]

    def test_recency_dominates_replies(self):
        from src.contracts import ThreadInfo

        now = datetime.now()
        threads = [
            ThreadInfo(tid="old_high", title="old", reply_count=100000,
                       last_post_at=now - timedelta(hours=71)),
            ThreadInfo(tid="new_low", title="new", reply_count=1,
                       last_post_at=now - timedelta(minutes=5)),
        ]
        ranked = NGACrawler._rank_board_threads(threads, max_hours=72)
        assert ranked[0].tid == "new_low"

    def test_fetch_board_selects_high_reply_when_limited(self, crawler, monkeypatch):
        from src.contracts import ThreadInfo

        now = datetime.now()
        threads = [
            ThreadInfo(tid="1", title="low", reply_count=1, last_post_at=now),
            ThreadInfo(tid="2", title="high", reply_count=5000, last_post_at=now),
        ]
        monkeypatch.setattr(crawler, "get_thread_list", lambda stid, page: threads if page == 1 else [])
        monkeypatch.setattr(crawler, "get_full_thread", lambda tid, max_pages=3, max_hours=0: [])
        fetched, _ = crawler.fetch_board("47206901", list_pages=1, max_threads=1, max_hours=72)
        assert [t.tid for t in fetched] == ["2"]
