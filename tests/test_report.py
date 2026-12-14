"""报告渲染器测试（纯离线，不导入 streamlit）。"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from src.contracts import (
    BoardReport,
    MarketSummary,
    SignalItem,
    StockEvidence,
    StockStat,
    ThreadInfo,
)
from src.report.renderer import render_html, render_markdown, save_report


def _make_report() -> BoardReport:
    """构造一份含个股、信号、证据的 BoardReport。"""
    now = datetime(2026, 12, 11, 18, 30, 0)
    summary = MarketSummary(
        stid="47206901",
        generated_at=now,
        total_threads=8,
        total_posts=412,
        analyzed_posts=356,
        unique_authors=87,
        emotion_index=63.8,
        greed_fear="贪婪",
        avg_sentiment=0.27,
        dispersion=0.42,
        bullish_ratio=0.52,
        bearish_ratio=0.23,
        neutral_ratio=0.25,
        sentiment_distribution={
            "strong_bullish": 20,
            "bullish": 140,
            "neutral": 120,
            "bearish": 56,
            "strong_bearish": 20,
        },
    )
    evidence = [
        StockEvidence(
            post_id="p1",
            tid="45881234",
            floor=12,
            excerpt="尾盘大单进场，明天看高开，准备加仓。",
            sentiment=0.62,
            label="strong_bullish",
            author="韭菜甲",
            timestamp=now - timedelta(hours=2),
        ),
        StockEvidence(
            post_id="p2",
            tid="45881234",
            floor=35,
            excerpt="估值已经透支，别再追了。",
            sentiment=-0.41,
            label="bearish",
            author="老韭菜",
            timestamp=now - timedelta(hours=1),
        ),
    ]
    stocks = [
        StockStat(
            code="300750",
            name="宁德时代",
            market="SZ",
            mentions=64,
            post_count=42,
            thread_count=5,
            unique_authors=18,
            main_post_count=2,
            bullish_posts=26,
            bearish_posts=8,
            neutral_posts=8,
            sentiment=0.61,
            sentiment_confidence=0.72,
            heat=87.3,
            score=80.4,
            rank=1,
            trend=0.125,
            evidence=evidence,
        ),
        StockStat(
            code="300059",
            name="东方财富",
            market="SZ",
            mentions=30,
            post_count=21,
            thread_count=4,
            unique_authors=11,
            main_post_count=0,
            bullish_posts=9,
            bearish_posts=8,
            neutral_posts=4,
            sentiment=0.05,
            sentiment_confidence=0.55,
            heat=61.2,
            score=55.0,
            rank=2,
            trend=-0.04,
        ),
        StockStat(
            code="002594",
            name="比亚迪",
            market="SZ",
            mentions=18,
            post_count=12,
            thread_count=3,
            unique_authors=7,
            main_post_count=1,
            bullish_posts=3,
            bearish_posts=7,
            neutral_posts=2,
            sentiment=-0.38,
            sentiment_confidence=0.66,
            heat=44.8,
            score=36.2,
            rank=3,
            trend=-0.21,
        ),
    ]
    signals = [
        SignalItem(
            stock_code="002594",
            stock_name="比亚迪",
            action="规避",
            signal_type="consensus_bearish",
            score=42.0,
            confidence=0.64,
            reason="空头帖子占比 58.3%，情绪连续走弱。",
            risk="若出现政策刺激，空头共识可能快速反转。",
            mentions=12,
            sentiment=-0.38,
            heat=44.8,
            evidence=["45881234#35 老韭菜：估值已经透支"],
        ),
        SignalItem(
            stock_code="300750",
            stock_name="宁德时代",
            action="关注",
            signal_type="consensus_bullish",
            score=88.5,
            confidence=0.78,
            reason="多头共识强，主楼多次点名且作者分散。",
            risk="热度偏高，注意拥挤交易的回撤风险。",
            mentions=42,
            sentiment=0.61,
            heat=87.3,
            evidence=["45881234#12 韭菜甲：尾盘大单进场"],
        ),
    ]
    threads = [
        ThreadInfo(
            tid="45881234",
            title="今天大时代怎么看？新能源还能上车吗",
            author="韭菜甲",
            author_uid="1001",
            reply_count=128,
            last_post_at=now - timedelta(minutes=5),
            stid="47206901",
            url="https://bbs.nga.cn/read.php?tid=45881234",
        )
    ]
    return BoardReport(
        stid="47206901",
        generated_at=now,
        summary=summary,
        stocks=stocks,
        signals=signals,
        threads=threads,
        meta={"board_name": "大时代新板块"},
    )


def test_render_markdown_contains_core_fields():
    md = render_markdown(_make_report())
    assert "NGAQuant 板块情绪日报" in md
    assert "47206901" in md
    assert "情绪指数" in md and "63.8" in md
    assert "贪婪" in md
    assert "52.0%" in md and "23.0%" in md and "25.0%" in md
    assert "+0.27" in md
    assert "宁德时代" in md and "300750" in md
    assert "看涨 / 看跌" in md
    assert "免责声明" in md and "数据口径" in md
    assert "暂无数据" not in md


def test_markdown_signal_table_sorted_by_score():
    md = render_markdown(_make_report())
    assert "| 股票 | 动作 | 类型 | 综合分 | 置信度 | 理由 |" in md
    assert "88.5" in md and "78.0%" in md
    assert "多头共识" in md and "空头共识" in md
    assert md.index("宁德时代（300750）") < md.index("比亚迪（002594）")


def test_markdown_evidence_citation_format():
    md = render_markdown(_make_report())
    assert "45881234#12 韭菜甲：" in md
    assert "45881234#35 老韭菜：" in md


def test_empty_report_renders_without_error():
    empty = BoardReport(
        stid="47206901",
        generated_at=datetime(2026, 12, 11, 18, 30, 0),
        summary=MarketSummary(stid="47206901"),
        stocks=[],
        signals=[],
        threads=[],
        meta={},
    )
    md = render_markdown(empty)
    page = render_html(empty)
    assert "暂无数据" in md
    assert "暂无数据" in page
    assert "0 帖" in md


def test_render_html_single_file_and_escaped():
    report = _make_report()
    report.stocks[0].name = "<script>alert(1)</script>"
    report.signals[0].reason = '</div><script>alert("x")</script>'
    page = render_html(report)

    assert page.startswith("<!DOCTYPE html>")
    assert "<html" in page and "</html>" in page
    assert "<style>" in page and "</style>" in page
    assert "bar-fill" in page and "width:" in page
    assert "<script>alert" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "&lt;/div&gt;" in page
    assert "http://" not in page and "https://" not in page
    assert "use_container_width" not in page


def test_save_report_writes_two_non_empty_files(tmp_path):
    report = _make_report()
    md_path, html_path = save_report(report, out_dir=str(tmp_path / "nested" / "output"))

    assert md_path.endswith(".md") and html_path.endswith(".html")
    assert re.search(r"report_47206901_20261211_183000\.md$", md_path)
    assert re.search(r"report_47206901_20261211_183000\.html$", html_path)

    from pathlib import Path

    md_file, html_file = Path(md_path), Path(html_path)
    assert md_file.is_file() and html_file.is_file()
    assert md_file.stat().st_size > 0 and html_file.stat().st_size > 0
    assert "NGAQuant 板块情绪日报" in md_file.read_text(encoding="utf-8")
    assert "<html" in html_file.read_text(encoding="utf-8")


def test_empty_report_save_does_not_crash(tmp_path):
    empty = BoardReport(
        stid="47206901",
        generated_at=None,
        summary=MarketSummary(stid="47206901"),
    )
    md_path, html_path = save_report(empty, out_dir=str(tmp_path))
    assert md_path and html_path
    assert "暂无数据" in render_markdown(empty)
