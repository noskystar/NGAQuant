"""NGAQuant Web 仪表盘 —— 以板块 BoardReport 为中心。

页面只消费 ``src.contracts.BoardReport``，不重新计算任何指标；
有 Cookie 时走实时抓取，没有 Cookie 时默认用内置示例报告预览。
"""
from __future__ import annotations

import html
import re
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import config
from src.contracts import (  # noqa: E402
    SENTIMENT_LABELS,
    BoardReport,
    MarketSummary,
    PostAnalysis,
    PostData,
    SignalItem,
    StockEvidence,
    StockStat,
    ThreadInfo,
    label_cn,
)
from src.report.renderer import (  # noqa: E402
    ACTION_COLORS,
    ACTION_ORDER,
    DATA_NOTES,
    DISCLAIMER,
    SIGNAL_TYPE_CN,
    render_markdown,
    save_report,
)

DEMO_STID = "47206901"
SOURCE_SAMPLE = "示例数据（无需 Cookie）"
SOURCE_LIVE = "实时抓取"
SOURCE_LOCAL = "读取本地最新报告"
CHART_COLORS = ["#d64545", "#ef8a8a", "#9aa3af", "#7fb4e8", "#2f7ed8"]
ACTION_ICONS = {"关注": "🔴", "观察": "🔵", "规避": "🟢", "反向警惕": "🟠"}
COOKIE_FILE = ROOT / "data" / "nga_cookie.txt"

st.set_page_config(page_title="NGAQuant · 散户情绪雷达", layout="wide")


# ============================================================
# 通用工具
# ============================================================
def _fmt_dt(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value) if value else "—"


def _take(key: str) -> Any:
    """读取并删除 session_state 中的一次性消息。"""
    value = st.session_state.get(key)
    if key in st.session_state:
        del st.session_state[key]
    return value


def _summary_of(report: BoardReport) -> MarketSummary:
    summary = getattr(report, "summary", None)
    return summary if isinstance(summary, MarketSummary) else MarketSummary()


def _short_error(exc: BaseException) -> str:
    message = " ".join(str(exc).split())
    return f"{type(exc).__name__}: {message[:280]}" if message else type(exc).__name__


def _store(
    report: BoardReport,
    threads: Sequence[ThreadInfo],
    posts_by_tid: Dict[str, List[PostData]],
    history: List[dict],
    source: str,
    is_demo: bool,
) -> None:
    st.session_state["report"] = report
    st.session_state["threads"] = list(threads)
    st.session_state["posts_by_tid"] = dict(posts_by_tid)
    st.session_state["history"] = list(history)
    st.session_state["data_source"] = source
    st.session_state["is_demo"] = is_demo
    st.session_state["report_stid"] = str(getattr(report, "stid", ""))


def _resolve_cookie(user_input: str) -> Tuple[str, str]:
    """Cookie 优先级：侧边栏输入 > 环境变量 > data/nga_cookie.txt。"""
    typed = (user_input or "").strip()
    if typed:
        return typed, "侧边栏输入"
    env_cookie = (os.environ.get("NGA_COOKIE") or "").strip()
    if env_cookie:
        return env_cookie, "环境变量 NGA_COOKIE"
    try:
        file_cookie = COOKIE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        file_cookie = ""
    if file_cookie:
        return file_cookie, "data/nga_cookie.txt"
    return "", "未配置"


def _init_state() -> None:
    defaults = {
        "report": None,
        "threads": [],
        "posts_by_tid": {},
        "history": [],
        "data_source": None,
        "is_demo": False,
        "data_marker": None,
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def _inject_css() -> None:
    st.markdown(
        """
<style>
.nga-sig{border:1px solid #e5e7eb;border-left-width:5px;border-radius:8px;
padding:10px 14px;margin:10px 0;background:#fff}
.nga-sig .head{display:flex;flex-wrap:wrap;gap:10px;align-items:baseline}
.nga-sig .head strong{font-size:.95rem}
.nga-badge{font-size:.75rem;padding:1px 8px;border-radius:999px;border:1px solid currentColor}
.nga-muted{color:#6b7280;font-size:.82rem}
.nga-reason{margin-top:6px;font-size:.88rem}
.nga-risk{margin-top:4px;font-size:.84rem;color:#9a3412}
.nga-evi{color:#6b7280;font-size:.84rem}
</style>
""",
        unsafe_allow_html=True,
    )


# ============================================================
# 示例数据（完全离线）
# ============================================================
_DEMO_STOCK_ROWS = [
    ("300750", "宁德时代", "SZ", 64, 42, 6, 18, 2, 26, 8, 8, 0.58, 0.74, 86.4, 79.2, 1, 0.18),
    ("600519", "贵州茅台", "SH", 55, 38, 5, 16, 1, 20, 9, 9, 0.34, 0.68, 82.1, 72.6, 2, 0.07),
    ("688981", "中芯国际", "SH", 48, 33, 5, 15, 2, 22, 5, 6, 0.47, 0.71, 76.8, 72.0, 3, 0.31),
    ("300059", "东方财富", "SZ", 41, 28, 4, 13, 1, 11, 10, 7, 0.02, 0.52, 68.5, 58.4, 4, -0.03),
    ("002594", "比亚迪", "SZ", 36, 25, 4, 12, 1, 9, 12, 4, -0.28, 0.63, 63.2, 47.6, 5, -0.16),
    ("601899", "紫金矿业", "SH", 29, 20, 3, 10, 0, 12, 3, 5, 0.36, 0.61, 55.9, 57.4, 6, 0.22),
    ("002230", "科大讯飞", "SZ", 24, 17, 3, 9, 1, 9, 3, 5, 0.29, 0.58, 48.7, 50.9, 7, 0.05),
    ("000001", "平安银行", "SZ", 21, 15, 2, 8, 0, 4, 8, 3, -0.31, 0.57, 42.3, 35.1, 8, -0.09),
    ("601318", "中国平安", "SH", 16, 12, 2, 6, 0, 3, 6, 3, -0.22, 0.49, 33.6, 29.4, 9, -0.02),
]

_DEMO_EVIDENCE_ROWS = [
    ("300750", "45881234", 12, "韭菜甲", "宁德时代这波调整到位了，尾盘大单明显，明天看高开。", 0.66, "strong_bullish"),
    ("300750", "45881234", 35, "老韭菜", "新能源车增速放缓是事实，但储能订单能撑住估值。", 0.34, "bullish"),
    ("688981", "45881235", 8, "半导体老哥", "28nm 扩产落地，国产替代逻辑没变，回调就是机会。", 0.71, "strong_bullish"),
    ("688981", "45881235", 21, "芯片观察员", "设备端还有卡脖子，别把预期打太满。", -0.15, "bearish"),
    ("600519", "45881236", 3, "喝酒吃药", "批价跌成这样，白酒这轮周期可能还没见底。", -0.28, "bearish"),
    ("600519", "45881236", 44, "囤酒人", "跌下来才有股息率，长期资金会接。", 0.22, "bullish"),
    ("300059", "45881239", 16, "券商钉子户", "成交量连续放大，东财弹性最大，但追高要小心。", 0.12, "bullish"),
    ("300059", "45881239", 27, "量化小白", "两融数据没起来，券商行情可能是一日游。", -0.35, "bearish"),
    ("002594", "45881240", 9, "电动车主", "价格战还没完，毛利率继续承压，先观望。", -0.42, "bearish"),
    ("002594", "45881240", 31, "迪粉头子", "销量还是第一，跌下来就是给机会。", 0.31, "bullish"),
    ("601899", "45881237", 5, "矿工", "铜金价格都在高位，紫金业绩确定性不错。", 0.52, "strong_bullish"),
    ("601899", "45881237", 14, "周期老手", "有色已经涨了一波，注意获利盘兑现。", -0.18, "bearish"),
    ("002230", "45881234", 58, "AI信徒", "讯飞星火迭代很快，教育硬件放量值得关注。", 0.41, "bullish"),
    ("002230", "45881234", 66, "冷静看盘", "估值太高，业绩兑现不了就是故事。", -0.26, "bearish"),
    ("000001", "45881238", 7, "银粉", "平安银行零售修复偏慢，资产质量还有压力。", -0.37, "bearish"),
    ("000001", "45881238", 19, "高股息猎手", "股息率摆在那，跌多了自然有人买。", 0.21, "bullish"),
    ("601318", "45881238", 33, "保险小兵", "中国平安新业务价值转正，但利率下行压制估值。", -0.12, "bearish"),
    ("601318", "45881238", 49, "长期主义者", "低位分批买保险，拿三年应该不亏。", 0.25, "bullish"),
]

_DEMO_THREAD_ROWS = [
    ("45881234", "大时代新板块开张，新能源还能追吗？", "韭菜甲", 168, 6),
    ("45881235", "中芯国际 28nm 扩产，国产替代逻辑还在吗", "半导体老哥", 96, 32),
    ("45881236", "茅台批价又跌了，白酒是不是要凉", "喝酒吃药", 142, 61),
    ("45881237", "今天紫金矿业放量，有色行情启动了？", "矿工", 78, 120),
    ("45881238", "平安银行中报怎么看，银行还能拿吗", "银粉", 54, 180),
    ("45881239", "东方财富成交量起来了，券商要动？", "券商钉子户", 88, 240),
    ("45881240", "比亚迪 7 月销量出炉，价格战还没完", "电动车主", 113, 300),
]

_DEMO_POST_ROWS = [
    ("45881234", 0, "韭菜甲", 6, "新板块第一天，大家主要聊新能源和半导体。宁德时代尾盘有大单，储能订单是主要逻辑。"),
    ("45881234", 12, "韭菜甲", 5, "宁德时代这波调整到位了，尾盘大单明显，明天看高开，准备加仓。"),
    ("45881234", 35, "老韭菜", 4, "新能源车增速放缓是事实，但储能订单能撑住估值，别一把梭。"),
    ("45881234", 58, "AI信徒", 3, "顺便说一句，科大讯飞星火迭代很快，教育硬件放量值得关注。"),
    ("45881235", 0, "半导体老哥", 8, "中芯国际 28nm 扩产落地，讨论国产替代还能走多远。"),
    ("45881235", 8, "半导体老哥", 7, "28nm 扩产落地，国产替代逻辑没变，回调就是机会。"),
    ("45881235", 21, "芯片观察员", 6, "设备端还有卡脖子，别把预期打太满。"),
    ("45881236", 0, "喝酒吃药", 10, "茅台批价继续下行，白酒板块情绪明显走弱。"),
    ("45881236", 3, "喝酒吃药", 9, "批价跌成这样，白酒这轮周期可能还没见底。"),
    ("45881236", 44, "囤酒人", 8, "跌下来才有股息率，长期资金会接。"),
    ("45881237", 0, "矿工", 12, "紫金矿业放量，铜金价格都在高位，有色讨论升温。"),
    ("45881237", 5, "矿工", 11, "铜金价格都在高位，紫金业绩确定性不错。"),
    ("45881237", 14, "周期老手", 10, "有色已经涨了一波，注意获利盘兑现。"),
    ("45881238", 0, "银粉", 14, "平安银行中报出来后，大家分歧很大。"),
    ("45881238", 7, "银粉", 13, "平安银行零售修复偏慢，资产质量还有压力。"),
    ("45881238", 19, "高股息猎手", 12, "股息率摆在那，跌多了自然有人买。"),
    ("45881238", 33, "保险小兵", 11, "中国平安新业务价值转正，但利率下行压制估值。"),
    ("45881238", 49, "长期主义者", 10, "低位分批买保险，拿三年应该不亏。"),
    ("45881239", 0, "券商钉子户", 16, "东财成交量放大，券商板块异动。"),
    ("45881239", 16, "券商钉子户", 15, "成交量连续放大，东财弹性最大，但追高要小心。"),
    ("45881239", 27, "量化小白", 14, "两融数据没起来，券商行情可能是一日游。"),
    ("45881240", 0, "电动车主", 18, "比亚迪销量公布，价格战讨论激烈。"),
    ("45881240", 9, "电动车主", 17, "价格战还没完，毛利率继续承压，先观望。"),
    ("45881240", 31, "迪粉头子", 16, "销量还是第一，跌下来就是给机会。"),
]


def _demo_posts() -> Dict[str, List[PostData]]:
    now = datetime.now()
    grouped: Dict[str, List[PostData]] = {}
    for tid, floor, author, hours_ago, content in _DEMO_POST_ROWS:
        post = PostData(
            post_id=f"{tid}_{floor}",
            tid=tid,
            floor=floor,
            author=author,
            author_uid=f"uid_{abs(hash(author)) % 10000}",
            content=content,
            timestamp=now - timedelta(hours=hours_ago),
            is_main_post=floor == 0,
        )
        grouped.setdefault(tid, []).append(post)
    return grouped


def _demo_evidence() -> Dict[str, List[StockEvidence]]:
    now = datetime.now()
    grouped: Dict[str, List[StockEvidence]] = {}
    for code, tid, floor, author, excerpt, sentiment, label in _DEMO_EVIDENCE_ROWS:
        grouped.setdefault(code, []).append(
            StockEvidence(
                post_id=f"{tid}_{floor}",
                tid=tid,
                floor=floor,
                excerpt=excerpt,
                sentiment=sentiment,
                label=label,
                author=author,
                timestamp=now - timedelta(hours=1),
            )
        )
    return grouped


def _demo_stocks() -> List[StockStat]:
    evidence = _demo_evidence()
    stocks: List[StockStat] = []
    now = datetime.now()
    for row in _DEMO_STOCK_ROWS:
        (code, name, market, mentions, posts, threads, authors, main, bull, bear,
         neutral, sentiment, confidence, heat, score, rank, trend) = row
        stocks.append(
            StockStat(
                code=code,
                name=name,
                market=market,
                mentions=mentions,
                post_count=posts,
                thread_count=threads,
                unique_authors=authors,
                main_post_count=main,
                bullish_posts=bull,
                bearish_posts=bear,
                neutral_posts=neutral,
                sentiment=sentiment,
                sentiment_confidence=confidence,
                heat=heat,
                score=score,
                rank=rank,
                trend=trend,
                first_seen_at=now - timedelta(days=6),
                last_seen_at=now - timedelta(minutes=rank * 7),
                threads=[],
                evidence=evidence.get(code, []),
            )
        )
    return stocks


def _demo_signals() -> List[SignalItem]:
    return [
        SignalItem(
            stock_code="300750", stock_name="宁德时代", action="关注",
            signal_type="consensus_bullish", score=82.4, confidence=0.78,
            reason="多头共识强（看涨 61.9%），储能订单反复被提及，作者分布分散。",
            risk="板块热度偏高，若放量滞涨需警惕拥挤交易回撤。",
            mentions=42, sentiment=0.58, heat=86.4,
            evidence=["45881234#12 韭菜甲：宁德时代这波调整到位了，尾盘大单明显。",
                      "45881234#35 老韭菜：储能订单能撑住估值，别一把梭。"],
        ),
        SignalItem(
            stock_code="688981", stock_name="中芯国际", action="关注",
            signal_type="emerging", score=76.1, confidence=0.66,
            reason="热度快速上升（趋势 +31.0%），扩产消息带动讨论，多头占优。",
            risk="设备端仍受限制，消息面兑现后可能快速降温。",
            mentions=33, sentiment=0.47, heat=76.8,
            evidence=["45881235#8 半导体老哥：28nm 扩产落地，国产替代逻辑没变。"],
        ),
        SignalItem(
            stock_code="600519", stock_name="贵州茅台", action="反向警惕",
            signal_type="crowded", score=71.8, confidence=0.61,
            reason="板块情绪指数 63.8 且茅台热度 82.1，讨论拥挤，历史上常出现反向波动。",
            risk="拥挤不等于见顶，基本面和资金面仍可能继续推高。",
            mentions=38, sentiment=0.34, heat=82.1,
            evidence=["45881236#3 喝酒吃药：批价跌成这样，白酒这轮周期可能还没见底。"],
        ),
        SignalItem(
            stock_code="300059", stock_name="东方财富", action="观察",
            signal_type="divergence", score=64.5, confidence=0.57,
            reason="多空帖子 11:10 势均力敌，成交量逻辑与两融数据相互矛盾。",
            risk="方向未明，追涨杀跌都容易被双向打脸。",
            mentions=28, sentiment=0.02, heat=68.5,
            evidence=["45881239#16 券商钉子户：成交量连续放大，东财弹性最大。",
                      "45881239#27 量化小白：两融数据没起来，可能是一日游。"],
        ),
        SignalItem(
            stock_code="002594", stock_name="比亚迪", action="规避",
            signal_type="consensus_bearish", score=47.2, confidence=0.69,
            reason="空头帖子占比 60.0%，价格战与毛利率承压成为主要叙事。",
            risk="若销量或政策超预期，空头共识可能快速反转。",
            mentions=25, sentiment=-0.28, heat=63.2,
            evidence=["45881240#9 电动车主：价格战还没完，毛利率继续承压。"],
        ),
        SignalItem(
            stock_code="601318", stock_name="中国平安", action="观察",
            signal_type="divergence", score=38.6, confidence=0.44,
            reason="看涨/看跌帖数接近，利率下行与高股息逻辑对冲，缺乏一致预期。",
            risk="低热度个股样本偏少，结论稳定性较差。",
            mentions=12, sentiment=-0.22, heat=33.6,
            evidence=["45881238#33 保险小兵：新业务价值转正，但利率下行压制估值。",
                      "45881238#49 长期主义者：低位分批买保险，拿三年应该不亏。"],
        ),
    ]


def _demo_history() -> List[dict]:
    now = datetime.now()
    emotions = [51.2, 49.8, 52.4, 55.1, 53.7, 57.8, 60.2, 58.6, 61.4, 59.9, 62.7, 64.1, 62.9, 63.8]
    history = []
    for offset, value in enumerate(emotions):
        history.append(
            {
                "generated_at": now - timedelta(days=len(emotions) - offset - 1),
                "emotion_index": value,
                "total_posts": 280 + offset * 6,
                "bullish_ratio": 0.46 + offset * 0.005,
                "bearish_ratio": 0.28 - offset * 0.004,
            }
        )
    return history


def _demo_threads() -> List[ThreadInfo]:
    now = datetime.now()
    return [
        ThreadInfo(
            tid=tid, title=title, author=author, reply_count=replies,
            last_post_at=now - timedelta(minutes=minutes), stid=DEMO_STID,
            url=f"https://bbs.nga.cn/read.php?tid={tid}",
        )
        for tid, title, author, replies, minutes in _DEMO_THREAD_ROWS
    ]


def _demo_report() -> BoardReport:
    now = datetime.now()
    summary = MarketSummary(
        stid=DEMO_STID,
        generated_at=now,
        total_threads=7,
        total_posts=412,
        analyzed_posts=356,
        unique_authors=87,
        emotion_index=63.8,
        greed_fear="贪婪",
        avg_sentiment=0.21,
        dispersion=0.42,
        bullish_ratio=0.520,
        bearish_ratio=0.213,
        neutral_ratio=0.267,
        sentiment_distribution={
            "strong_bullish": 30,
            "bullish": 155,
            "neutral": 95,
            "bearish": 60,
            "strong_bearish": 16,
        },
        hot_keywords=[{"word": "储能", "count": 42}, {"word": "国产替代", "count": 35}],
        notes=["示例数据由内置样例生成，仅用于验证页面渲染，不代表真实板块情绪。"],
    )
    return BoardReport(
        stid=DEMO_STID,
        generated_at=now,
        summary=summary,
        stocks=_demo_stocks(),
        signals=_demo_signals(),
        threads=_demo_threads(),
        meta={"board_name": "大时代新板块（示例）", "demo": True},
    )


def _install_demo() -> None:
    report = _demo_report()
    _store(report, report.threads, _demo_posts(), _demo_history(), SOURCE_SAMPLE, True)


# ============================================================
# 数据加载（实时 / 本地）
# ============================================================
def _load_repository():
    try:
        from src.store.repository import Repository

        return Repository()
    except Exception as exc:  # pragma: no cover - 依赖 lead 模块
        st.session_state["load_error"] = (
            f"本地存储模块不可用（{_short_error(exc)}）。请先用 cli.py 生成报告，"
            "或切换到「示例数据」预览。"
        )
        return None


def _load_history(stid: str) -> List[dict]:
    """读取历史快照；失败时静默降级为空（历史图只是增强信息）。"""
    try:
        from src.store.repository import Repository

        return list(Repository().history(stid, days=30) or [])
    except Exception:
        return []


def _install_local(stid: str) -> None:
    repo = _load_repository()
    if repo is None:
        return
    try:
        available = [str(item) for item in (repo.available_stids() or [])]
        if stid not in available:
            st.session_state["load_error"] = (
                f"本地库中没有板块 {stid} 的报告。请先运行 `python cli.py analyze --stid {stid}`，"
                "或在侧边栏切换回「示例数据」。"
            )
            return
        report = repo.latest_report(stid)
        if report is None:
            st.session_state["load_error"] = f"板块 {stid} 没有可用的报告快照，请重新运行分析。"
            return
        posts_by_tid = _local_posts(repo, getattr(report, "threads", None) or [])
        _store(report, getattr(report, "threads", None) or [], posts_by_tid,
               _load_history(stid), SOURCE_LOCAL, False)
        st.session_state["notice"] = f"已从本地库加载板块 {stid} 的最新报告。"
    except Exception as exc:
        st.session_state["load_error"] = f"读取本地报告失败：{_short_error(exc)}"


def _local_posts(repo, threads: Sequence[ThreadInfo]) -> Dict[str, List[PostData]]:
    result: Dict[str, List[PostData]] = {}
    for thread in threads[:10]:
        try:
            posts = repo.thread_posts(str(thread.tid), limit=20)
        except Exception:
            continue
        if posts:
            result[str(thread.tid)] = list(posts)
    return result


def _load_pipeline_modules():
    """延迟导入抓取/分析模块，缺失时给出可操作提示而不是 traceback。"""
    try:
        from src.analyzer.aggregator import BoardAggregator
        from src.analyzer.sentiment import SentimentEngine
        from src.analyzer.signals import generate_signals
        from src.analyzer.stock_catalog import StockCatalog
        from src.crawler import nga_client

        return {
            "NGACrawler": nga_client.NGACrawler,
            "NGAAuthError": getattr(nga_client, "NGAAuthError", None),
            "SentimentEngine": SentimentEngine,
            "StockCatalog": StockCatalog,
            "BoardAggregator": BoardAggregator,
            "generate_signals": generate_signals,
        }
    except Exception as exc:
        st.error(
            f"抓取/分析模块尚未就绪（{_short_error(exc)}）。"
            "可以先用内置示例数据预览页面；等 crawler / analyzer 模块落地后重试。"
        )
        return None


# ============================================================
# 抓取 + 分析流水线
# ============================================================
def _fetch_threads(crawler, cfg: dict, status) -> List[ThreadInfo]:
    threads: List[ThreadInfo] = []
    seen = set()
    for page in range(1, cfg["list_pages"] + 1):
        status.write(f"读取板块列表第 {page} 页…")
        for thread in crawler.get_thread_list(cfg["stid"], page=page):
            tid = str(thread.tid)
            if tid in seen:
                continue
            seen.add(tid)
            threads.append(thread)
    return threads


def _analyze_threads(crawler, threads: Sequence[ThreadInfo], cfg: dict, mods: dict, status):
    all_posts: List[PostData] = []
    posts_by_tid: Dict[str, List[PostData]] = {}
    progress = st.progress(0.0, text="逐帖抓取楼层…")
    for index, thread in enumerate(threads, start=1):
        try:
            posts = crawler.get_full_thread(
                thread.tid, max_pages=cfg["max_pages"], max_hours=cfg["max_hours"]
            )
        except Exception as exc:
            st.warning(f"帖子 {thread.tid} 抓取失败，已跳过：{_short_error(exc)}")
            posts = []
        if posts:
            posts_by_tid[str(thread.tid)] = list(posts)
            all_posts.extend(posts)
        progress.progress(index / len(threads), text=f"抓取楼层 {index}/{len(threads)} 帖")
    progress.empty()
    if not all_posts:
        return posts_by_tid, []

    status.write(f"情感分析 {len(all_posts)} 条楼层…")
    engine = mods["SentimentEngine"](use_llm=cfg["use_llm"])
    scores = engine.analyze_batch([post.content or "" for post in all_posts])
    catalog = mods["StockCatalog"].load()
    from src.pipeline import compute_thread_weights

    thread_meta = compute_thread_weights(threads)
    analyses: List[PostAnalysis] = []
    for post, score in zip(all_posts, scores):
        matches = catalog.match(post.content or "")
        replies, thread_weight = thread_meta.get(str(post.tid), (0, 1.0))
        analyses.append(
            PostAnalysis(
                post=post,
                sentiment=score,
                stocks=list(dict.fromkeys(m.code for m in matches if getattr(m, "code", None))),
                stock_mentions={m.code: int(getattr(m, "count", 1)) for m in matches},
                stock_names={m.code: m.name for m in matches},
                thread_reply_count=replies,
                thread_weight=thread_weight,
            )
        )
    return posts_by_tid, analyses


def _aggregate(cfg: dict, threads: Sequence[ThreadInfo], analyses: List[PostAnalysis], mods: dict):
    aggregator = mods["BoardAggregator"](min_post_count=cfg["min_posts"])
    report = aggregator.aggregate(
        cfg["stid"], analyses, threads=list(threads), generated_at=datetime.now()
    )
    report.signals = list(
        mods["generate_signals"](report, min_posts=max(5, cfg["min_posts"]), top_n=15) or []
    )
    if not getattr(report, "threads", None):
        report.threads = list(threads)
    return report


def _persist_run(
    threads: Sequence[ThreadInfo],
    analyses: Sequence[PostAnalysis],
    report: BoardReport,
) -> Optional[str]:
    """把实时结果写入本地库；失败返回错误说明，绝不抛异常影响页面。"""
    try:
        from src.store.repository import Repository
    except Exception as exc:
        return f"本地存储模块不可用（{_short_error(exc)}）"

    try:
        repo = Repository()
    except Exception as exc:
        return f"打开本地库失败（{_short_error(exc)}）"

    errors: List[str] = []
    steps = (
        ("主题帖", lambda: repo.save_threads(list(threads))),
        ("楼层", lambda: repo.save_posts(list(analyses))),
        ("报告快照", lambda: repo.save_report(report)),
    )
    for label, action in steps:
        try:
            action()
        except Exception as exc:
            errors.append(f"{label}：{_short_error(exc)}")
    return "；".join(errors) if errors else None


def _run_pipeline(cfg: dict) -> None:
    if not cfg["cookie"]:
        st.error(
            "实时抓取需要 NGA Cookie：NGA 的板块页与帖子页都要求登录。请在侧边栏粘贴完整 Cookie，"
            "或设置环境变量 NGA_COOKIE / 写入 data/nga_cookie.txt 后重试。"
        )
        return
    mods = _load_pipeline_modules()
    if mods is None:
        return

    with st.status("正在抓取并分析板块数据…", expanded=True) as status:
        completed = False
        try:
            crawler = mods["NGACrawler"](cookie=cfg["cookie"])
            status.write("拉取板块主题帖列表…")
            threads = _fetch_threads(crawler, cfg, status)
            if not threads:
                status.update(label="未获取到主题帖", state="error")
                st.error(
                    "板块列表为空：请确认 stid 是否正确（默认 47206901）、Cookie 是否有效，"
                    "以及是否触发了论坛访问限制。"
                )
                return
            posts_by_tid, analyses = _analyze_threads(crawler, threads, cfg, mods, status)
            if not analyses:
                status.update(label="未抓取到可用楼层", state="error")
                st.error(
                    "没有抓到任何楼层：可能是 Cookie 失效或帖子需要更高权限。"
                    "请先点击「检查登录」，再适当降低「列表页数 / 每帖最大页数」。"
                )
                return
            status.write(f"聚合 {len(analyses)} 条分析并生成信号…")
            report = _aggregate(cfg, threads, analyses, mods)
            report.summary.total_threads = len(threads)
            report.summary.total_posts = sum(len(items) for items in posts_by_tid.values())
            report.summary.analyzed_posts = len(analyses)

            # 实时结果落库，供「读取本地最新报告」与历史曲线复用；失败只提示不崩页
            status.write("写入本地库（主题帖 / 楼层 / 报告快照）…")
            save_error = _persist_run(threads, analyses, report)
            saved_note = "" if save_error else "，已写入本地库"
            if save_error:
                status.write(f"本地库写入失败：{save_error}")
                st.session_state["save_warning"] = (
                    f"实时结果已展示，但写入本地库失败：{save_error}。"
                    "页面数据仍可用；请检查 data/ 写入权限或稍后重试。"
                )

            history = _load_history(cfg["stid"])
            _store(report, threads, posts_by_tid, history, SOURCE_LIVE, False)
            st.session_state["data_marker"] = "live"
            st.session_state["notice"] = (
                f"分析完成：{report.summary.total_posts} 帖 / "
                f"{len(report.stocks)} 只个股 / {len(report.signals)} 条信号{saved_note}。"
            )
            status.update(label="分析完成", state="complete")
            completed = True
        except Exception as exc:
            completed = False
            auth_error = mods.get("NGAAuthError")
            status.update(label="分析失败", state="error")
            if auth_error is not None and isinstance(exc, auth_error):
                st.error(
                    f"Cookie 无效或已过期（{_short_error(exc)}）。请重新登录 bbs.nga.cn，"
                    "复制最新的 ngaPassportUid / ngaPassportCid 后重试。"
                )
            else:
                st.error(
                    f"抓取/分析失败：{_short_error(exc)}。可尝试：① 点击「检查登录」验证 Cookie；"
                    "② 降低列表页数或每帖最大页数；③ 稍后重试避免触发论坛频率限制。"
                )
    if completed:
        st.rerun()


def _check_login(cookie: str) -> None:
    if not cookie:
        st.error(
            "尚未提供 Cookie。请粘贴浏览器中的完整 Cookie（含 ngaPassportUid / ngaPassportCid），"
            "或配置 NGA_COOKIE 环境变量。"
        )
        return
    try:
        from src.crawler.nga_client import NGACrawler

        ok, message = NGACrawler(cookie=cookie).check_login()
    except Exception as exc:
        st.error(f"登录检查失败：{_short_error(exc)}。请确认 crawler 模块可用且网络正常。")
        return
    if ok:
        st.success(f"登录成功：{message or 'Cookie 有效'}")
    else:
        st.warning(
            f"未登录：{message or 'Cookie 无效'}\n\n"
            "操作指引：浏览器登录 bbs.nga.cn → 打开开发者工具 → Network 中任意请求 → "
            "复制 Request Headers 里的 Cookie 整串（至少包含 ngaPassportUid、ngaPassportCid）"
            "→ 粘贴到侧边栏。Cookie 只保存在当前会话内存中。"
        )


# ============================================================
# 侧边栏
# ============================================================
def _render_sidebar() -> dict:
    with st.sidebar:
        st.title("🎛️ 控制台")
        stid = st.text_input(
            "板块 stid", value=DEMO_STID, key="stid_input",
            help="默认 47206901（大时代新板块）；也可填其他子版块 ID。",
        ).strip() or DEMO_STID
        st.caption(f"板块地址：https://bbs.nga.cn/thread.php?stid={stid}")

        cookie_raw = st.text_input(
            "NGA Cookie", type="password", key="cookie_input",
            help="仅保存在当前会话内存，不落盘。也可设置环境变量 NGA_COOKIE 或写入 data/nga_cookie.txt。",
        )
        cookie, cookie_from = _resolve_cookie(cookie_raw)
        st.caption(f"Cookie 来源：{cookie_from} ・ 不写入磁盘")

        check_clicked = st.button("🔐 检查登录", width="stretch")
        st.divider()

        source_options = [SOURCE_SAMPLE, SOURCE_LIVE, SOURCE_LOCAL]
        default_source_index = 1 if cookie else 0
        try:
            from src.store.repository import Repository

            if Repository().latest_report(config.nga.stid):
                default_source_index = source_options.index(SOURCE_LOCAL)
        except Exception:
            pass
        source = st.radio(
            "数据源", source_options,
            index=default_source_index,
            help="有本地快照时默认读取最近一次分析结果；也可实时抓取或使用内置示例。",
        )
        st.subheader("⚙️ 分析参数")
        list_pages = st.slider("列表页数", 1, 5, 2, help="每页约 20 个主题帖。")
        max_pages = st.slider(
            "每帖最大页数（0=自动）", 0, 20, 0,
            help="0=从最后一页倒序翻到时间窗边界（安全上限15页）；调大覆盖更早回复。",
        )
        max_hours = st.selectbox(
            "时间范围", [0, 24, 72, 168], index=2,
            format_func=lambda h: "全部" if h == 0 else f"近 {h} 小时",
        )
        min_posts = st.slider(
            "最少提及帖数", 3, 10, 5,
            help="同时用于个股榜过滤与信号门槛；提高可降低低样本噪声。",
        )
        use_llm = st.toggle(
            "启用 LLM 增强", value=False,
            help="默认关闭。开启需要 MINIMAX_API_KEY，失败会自动回退词典引擎。",
        )
        run_clicked = st.button("🚀 抓取并分析", type="primary", width="stretch")
        st.caption("抓取会遵守请求间隔；首次分析可能较慢，请耐心等待。")

    return {
        "stid": stid,
        "cookie": cookie,
        "check_clicked": check_clicked,
        "source": source,
        "list_pages": list_pages,
        "max_pages": max_pages,
        "max_hours": max_hours,
        "min_posts": min_posts,
        "use_llm": use_llm,
        "run_clicked": run_clicked,
    }


def _render_export(report: BoardReport, frame: Optional[pd.DataFrame]) -> None:
    with st.sidebar:
        st.divider()
        st.subheader("⬇️ 导出")
        generated = getattr(report, "generated_at", None) or datetime.now()
        stamp = generated.strftime("%Y%m%d_%H%M%S") if isinstance(generated, datetime) else "report"
        st.download_button(
            "下载 Markdown 日报", render_markdown(report),
            file_name=f"report_{getattr(report, 'stid', 'board')}_{stamp}.md",
            mime="text/markdown", width="stretch",
        )
        if frame is not None and not frame.empty:
            st.download_button(
                "下载个股 CSV", frame.to_csv(index=False).encode("utf-8-sig"),
                file_name=f"stocks_{getattr(report, 'stid', 'board')}_{stamp}.csv",
                mime="text/csv", width="stretch",
            )
        if st.button("保存到 output/（md + html）", width="stretch"):
            try:
                md_path, html_path = save_report(report)
                st.success(f"已保存：{Path(md_path).name} / {Path(html_path).name}")
            except Exception as exc:
                st.error(f"保存失败：{_short_error(exc)}")


# ============================================================
# 主区渲染
# ============================================================
def _render_header(report: BoardReport) -> None:
    st.title("📊 NGAQuant · 散户情绪雷达")
    summary = _summary_of(report)
    st.caption(
        f"板块 {getattr(report, 'stid', '—')} ・ 生成于 {_fmt_dt(getattr(report, 'generated_at', None))} ・ "
        f"样本 {summary.analyzed_posts} 帖 / {summary.unique_authors} 位作者 ・ "
        f"数据源：{st.session_state.get('data_source') or '—'}"
    )
    if st.session_state.get("is_demo"):
        st.warning(
            "⚠️ 示例数据：当前展示内置 demo 报告（9 只个股 / 6 条信号），不依赖网络。"
            "填写 Cookie 后点击「抓取并分析」即可查看实时数据，或切换到「读取本地最新报告」。"
        )
    load_error = _take("load_error")
    if load_error:
        st.error(load_error)
    save_warning = _take("save_warning")
    if save_warning:
        st.warning(save_warning)
    notice = _take("notice")
    if notice:
        st.info(notice)


def _render_metrics(report: BoardReport) -> None:
    summary = _summary_of(report)
    columns = st.columns(6)
    cards = [
        ("情绪指数", f"{summary.emotion_index:.1f}"),
        ("贪恐", str(summary.greed_fear or "中性")),
        ("样本帖数", str(summary.analyzed_posts)),
        ("独立作者", str(summary.unique_authors)),
        ("看涨 / 看跌", f"{summary.bullish_ratio * 100:.1f}% / {summary.bearish_ratio * 100:.1f}%"),
        ("分歧度", f"{summary.dispersion:.2f}"),
    ]
    for column, (label, value) in zip(columns, cards):
        with column:
            st.metric(label, value, border=True)


def _gauge_figure(summary: MarketSummary) -> go.Figure:
    value = float(summary.emotion_index)
    steps = [
        {"range": [0, 20], "color": "#2f7ed8"},
        {"range": [20, 40], "color": "#7fb4e8"},
        {"range": [40, 60], "color": "#c7ccd4"},
        {"range": [60, 80], "color": "#ef8a8a"},
        {"range": [80, 100], "color": "#d64545"},
    ]
    bar_color = next(
        (step["color"] for step in steps if step["range"][0] <= value <= step["range"][1]),
        "#9aa3af",
    )
    figure = go.Figure(
        go.Indicator(
            mode="gauge+number",
            value=value,
            number={"font": {"size": 40}, "suffix": ""},
            gauge={
                "axis": {"range": [0, 100], "tickcolor": "#9aa3af"},
                "bar": {"color": bar_color, "thickness": 0.30},
                "bgcolor": "white",
                "borderwidth": 1,
                "bordercolor": "#e5e7eb",
                "steps": steps,
            },
        )
    )
    figure.update_layout(
        height=260, margin={"l": 16, "r": 16, "t": 46, "b": 10},
        title={"text": "板块情绪指数", "font": {"size": 15}},
        font={"family": "-apple-system, PingFang SC, Microsoft YaHei, sans-serif"},
    )
    return figure


def _pie_figure(summary: MarketSummary) -> Optional[go.Figure]:
    distribution = getattr(summary, "sentiment_distribution", None) or {}
    counts = [int(distribution.get(label, 0)) for label in SENTIMENT_LABELS]
    if sum(counts) <= 0:
        return None
    figure = go.Figure(
        go.Pie(
            labels=[label_cn(label) for label in SENTIMENT_LABELS],
            values=counts,
            hole=0.45,
            sort=False,
            marker={"colors": CHART_COLORS},
            textinfo="label+percent",
        )
    )
    figure.update_layout(
        height=260, margin={"l": 10, "r": 10, "t": 40, "b": 10},
        title={"text": "情感分布", "font": {"size": 15}},
        showlegend=False,
        font={"family": "-apple-system, PingFang SC, Microsoft YaHei, sans-serif"},
    )
    return figure


def _render_charts(report: BoardReport) -> None:
    summary = _summary_of(report)
    left, right = st.columns(2)
    with left:
        st.plotly_chart(_gauge_figure(summary), width="stretch")
    with right:
        pie = _pie_figure(summary)
        if pie is None:
            st.info("暂无情感分布数据，完成一次带样本的分析后展示。")
        else:
            st.plotly_chart(pie, width="stretch")
    history = st.session_state.get("history") or []
    if history:
        _render_history(history)


def _render_history(history: Sequence[dict]) -> None:
    frame = pd.DataFrame(list(history))
    if "generated_at" not in frame.columns or "emotion_index" not in frame.columns:
        return
    frame = frame.sort_values("generated_at")
    figure = go.Figure(
        go.Scatter(
            x=frame["generated_at"], y=frame["emotion_index"],
            mode="lines+markers", line={"color": "#d64545", "width": 2},
            marker={"size": 6}, name="情绪指数",
        )
    )
    figure.update_layout(
        height=240, margin={"l": 10, "r": 10, "t": 40, "b": 20},
        title={"text": "历史情绪走势", "font": {"size": 15}},
        yaxis={"range": [0, 100], "title": "情绪指数"},
        xaxis={"title": ""},
        font={"family": "-apple-system, PingFang SC, Microsoft YaHei, sans-serif"},
    )
    st.plotly_chart(figure, width="stretch")


def _render_signal_card(signal: SignalItem) -> None:
    action = str(getattr(signal, "action", "") or "观察")
    color = ACTION_COLORS.get(action, "#6b7280")
    name = html.escape(str(getattr(signal, "stock_name", "") or "—"))
    code = html.escape(str(getattr(signal, "stock_code", "") or "—"))
    reason = html.escape(str(getattr(signal, "reason", "") or "—"))
    risk = html.escape(str(getattr(signal, "risk", "") or "")) if getattr(signal, "risk", "") else ""
    signal_type = html.escape(SIGNAL_TYPE_CN.get(getattr(signal, "signal_type", ""), getattr(signal, "signal_type", "") or "其他"))
    block = (
        f'<div class="nga-sig" style="border-left-color:{color}">'
        f'<div class="head"><strong>{name}（{code}）</strong>'
        f'<span class="nga-badge" style="color:{color}">{html.escape(action)}</span>'
        f'<span class="nga-muted">综合分 {float(getattr(signal, "score", 0)):.1f}</span>'
        f'<span class="nga-muted">置信度 {float(getattr(signal, "confidence", 0)) * 100:.1f}%</span>'
        f'<span class="nga-muted">{signal_type}</span></div>'
        f'<div class="nga-reason">理由：{reason}</div>'
        + (f'<div class="nga-risk">风险：{risk}</div>' if risk else "")
        + "</div>"
    )
    st.markdown(block, unsafe_allow_html=True)
    evidence = [str(item) for item in (getattr(signal, "evidence", None) or []) if str(item).strip()]
    if evidence:
        with st.expander(f"📎 证据（{len(evidence)} 条）"):
            for item in evidence:
                st.markdown(f"- {item}")


def _render_signals(report: BoardReport) -> None:
    st.subheader("🎯 交易信号")
    signals = sorted(
        list(getattr(report, "signals", None) or []),
        key=lambda item: float(getattr(item, "score", 0) or 0), reverse=True,
    )
    if not signals:
        st.info("暂无信号：样本不足或没有股票满足触发条件，可降低「最少提及帖数」后重试。")
        return
    grouped: Dict[str, List[SignalItem]] = {}
    for signal in signals:
        grouped.setdefault(str(getattr(signal, "action", "") or "观察"), []).append(signal)
    ordered = [action for action in ACTION_ORDER if action in grouped]
    ordered += [action for action in grouped if action not in ACTION_ORDER]
    for action in ordered:
        icon = ACTION_ICONS.get(action, "⚪")
        st.markdown(f"##### {icon} {action}（{len(grouped[action])} 条）")
        for signal in grouped[action]:
            _render_signal_card(signal)


def _stock_frame(stocks: Sequence[StockStat]) -> pd.DataFrame:
    rows = []
    for stock in stocks:
        rows.append(
            {
                "代码": str(getattr(stock, "code", "")),
                "名称": str(getattr(stock, "name", "")),
                "提及": int(getattr(stock, "post_count", 0)),
                "作者": int(getattr(stock, "unique_authors", 0)),
                "多空": f"{int(getattr(stock, 'bullish_posts', 0))}/{int(getattr(stock, 'bearish_posts', 0))}",
                "情绪": float(getattr(stock, "sentiment", 0)),
                "热度": float(getattr(stock, "heat", 0)),
                "趋势": float(getattr(stock, "trend", 0)) * 100,
                "主楼": int(getattr(stock, "main_post_count", 0)),
            }
        )
    return pd.DataFrame(rows)


def _render_stock_detail(stock: StockStat, posts_by_tid: Dict[str, List[PostData]]) -> None:
    with st.container(border=True):
        st.markdown(
            f"#### {getattr(stock, 'name', '—')}（{getattr(stock, 'code', '—')}）"
        )
        st.caption(
            f"提及 {int(getattr(stock, 'post_count', 0))} 帖 ・ "
            f"独立作者 {int(getattr(stock, 'unique_authors', 0))} ・ "
            f"多空 {int(getattr(stock, 'bullish_posts', 0))}/{int(getattr(stock, 'bearish_posts', 0))} ・ "
            f"净情绪 {float(getattr(stock, 'sentiment', 0)):+.2f} ・ "
            f"热度 {float(getattr(stock, 'heat', 0)):.1f} ・ "
            f"综合分 {float(getattr(stock, 'score', 0)):.1f}"
        )
        left, right = st.columns([1, 1])
        with left:
            st.plotly_chart(_radar_figure(stock), width="stretch")
        with right:
            evidence = list(getattr(stock, "evidence", None) or [])
            st.markdown("**证据帖子**")
            if not evidence:
                st.caption("暂无证据帖子。")
            for item in evidence[:8]:
                _render_evidence(item, posts_by_tid)


def _radar_figure(stock: StockStat) -> go.Figure:
    post_count = max(1, int(getattr(stock, "post_count", 0)))
    values = [
        (float(getattr(stock, "sentiment", 0)) + 1) / 2 * 100,
        float(getattr(stock, "heat", 0)),
        float(getattr(stock, "score", 0)),
        int(getattr(stock, "main_post_count", 0)) / post_count * 100,
        int(getattr(stock, "unique_authors", 0)) / post_count * 100,
    ]
    values = [max(0.0, min(100.0, value)) for value in values]
    theta = ["情绪", "热度", "综合分", "主楼占比", "作者广度"]
    name = str(getattr(stock, "name", ""))
    figure = go.Figure(
        go.Scatterpolar(
            r=values + [values[0]], theta=theta + [theta[0]],
            fill="toself", name=name,
            line={"color": "#d64545"}, marker={"size": 6},
        )
    )
    figure.update_layout(
        height=300, margin={"l": 40, "r": 40, "t": 30, "b": 30},
        polar={"radialaxis": {"range": [0, 100], "showticklabels": False}},
        showlegend=False,
        font={"family": "-apple-system, PingFang SC, Microsoft YaHei, sans-serif"},
    )
    return figure


def _render_evidence(item: StockEvidence, posts_by_tid: Dict[str, List[PostData]]) -> None:
    tid = str(getattr(item, "tid", ""))
    floor = int(getattr(item, "floor", 0))
    author = str(getattr(item, "author", "") or "匿名")
    sentiment = float(getattr(item, "sentiment", 0))
    label = label_cn(str(getattr(item, "label", "")))
    excerpt = str(getattr(item, "excerpt", "") or "")
    excerpt = re.sub(r"(?i)Reply to Post by\s*\([^)]*\)", " ", excerpt)
    excerpt = re.sub(r"(?i)Reply to Post by[^\n]*", " ", excerpt)
    st.markdown(
        f"- `{tid}#{floor}` **{html.escape(author)}** ・ {html.escape(label)}"
        f"（{sentiment:+.2f}） ・ {html.escape(excerpt[:90])}"
    )
    original = _find_post_text(posts_by_tid, tid, floor)
    with st.expander(f"查看原文 {tid}#{floor}"):
        st.text(original or excerpt or "暂无原文（可用「读取本地最新报告」加载完整楼层）")


def _find_post_text(posts_by_tid: Dict[str, List[PostData]], tid: str, floor: int) -> str:
    for post in posts_by_tid.get(str(tid), []) or []:
        if int(getattr(post, "floor", -1)) == floor:
            return str(getattr(post, "content", "") or "")
    return ""


def _render_stock_board(report: BoardReport) -> Optional[pd.DataFrame]:
    st.subheader("📈 个股热度榜")
    stocks = sorted(
        list(getattr(report, "stocks", None) or []),
        key=lambda item: float(getattr(item, "heat", 0) or 0), reverse=True,
    )
    if not stocks:
        st.info("暂无个股数据：当前样本未匹配到股票，或分析尚未完成。")
        return None
    main_only = st.toggle("仅看主楼提及", value=False, help="只保留在主题帖主楼被提到的个股。")
    shown = [s for s in stocks if int(getattr(s, "main_post_count", 0)) > 0] if main_only else stocks
    if not shown:
        st.info("没有个股出现在主楼提及中，关闭过滤查看全部。")
        return None
    frame = _stock_frame(shown)
    st.dataframe(
        frame, width="stretch", hide_index=True,
        column_config={
            "代码": st.column_config.TextColumn("代码", width="small"),
            "名称": st.column_config.TextColumn("名称", width="medium"),
            "情绪": st.column_config.NumberColumn("情绪", format="%+.2f"),
            "热度": st.column_config.ProgressColumn("热度", min_value=0, max_value=100, format="%.1f"),
            "趋势": st.column_config.NumberColumn("趋势", format="%+.1f%%"),
        },
    )
    labels = {row["代码"]: f'{row["代码"]} {row["名称"]}' for _, row in frame.iterrows()}
    selected = st.selectbox(
        "查看个股详情", list(frame["代码"]),
        format_func=lambda code: labels.get(code, code), key="stock_detail_code",
    )
    stock = next((s for s in shown if str(getattr(s, "code", "")) == selected), None)
    if stock is not None:
        _render_stock_detail(stock, st.session_state.get("posts_by_tid") or {})
    return frame


def _render_threads(report: BoardReport) -> None:
    st.subheader("🧵 板块帖子")
    threads = list(st.session_state.get("threads") or getattr(report, "threads", None) or [])
    if not threads:
        st.info("暂无主题帖数据。")
        return
    frame = pd.DataFrame(
        [
            {
                "标题": str(getattr(thread, "title", "")),
                "作者": str(getattr(thread, "author", "")),
                "回复数": int(getattr(thread, "reply_count", 0)),
                "最后回复": _fmt_dt(getattr(thread, "last_post_at", None)),
            }
            for thread in threads
        ]
    )
    st.dataframe(frame, width="stretch", hide_index=True)
    titles = {str(getattr(t, "tid", "")): str(getattr(t, "title", "")) for t in threads}
    selected = st.selectbox(
        "展开主题帖（最近楼层）", list(titles),
        format_func=lambda tid: f"{tid} · {titles.get(tid, '')}", key="thread_select",
    )
    posts = (st.session_state.get("posts_by_tid") or {}).get(selected) or _load_thread_posts(selected)
    if not posts:
        st.caption("该帖暂无已缓存楼层；可用「读取本地最新报告」从本地库加载，或先执行实时抓取。")
        return
    for post in posts[:10]:
        title = f"#{getattr(post, 'floor', 0)} {getattr(post, 'author', '') or '匿名'} ・ {_fmt_dt(getattr(post, 'timestamp', None))}"
        with st.expander(title, expanded=False):
            st.text(str(getattr(post, "content", "") or "")[:1200])


def _load_thread_posts(tid: str) -> List[PostData]:
    try:
        from src.store.repository import Repository

        return list(Repository().thread_posts(str(tid), limit=20) or [])
    except Exception:
        return []


def _render_footer(report: BoardReport) -> None:
    st.divider()
    with st.expander("📐 数据口径"):
        st.markdown("\n".join(f"- {note}" for note in DATA_NOTES))
    with st.expander("⚠️ 免责声明"):
        st.markdown(f"> {DISCLAIMER}")
    st.caption(
        f"NGAQuant v2 ・ 报告生成时间 {_fmt_dt(getattr(report, 'generated_at', None))} ・ "
        f"板块 {getattr(report, 'stid', '—')}"
    )


# ============================================================
# 入口
# ============================================================
def _sync_source(cfg: dict) -> None:
    source = cfg["source"]
    if source == SOURCE_SAMPLE:
        if st.session_state.get("data_marker") != "sample":
            _install_demo()
            st.session_state["data_marker"] = "sample"
    elif source == SOURCE_LOCAL:
        marker = f"local:{cfg['stid']}"
        if st.session_state.get("data_marker") != marker:
            st.session_state["data_marker"] = marker
            _install_local(cfg["stid"])


def main() -> None:
    _init_state()
    _inject_css()
    cfg = _render_sidebar()

    if cfg["check_clicked"]:
        _check_login(cfg["cookie"])
    if cfg["run_clicked"]:
        _run_pipeline(cfg)

    _sync_source(cfg)
    if st.session_state.get("report") is None:
        _install_demo()
        st.session_state["data_marker"] = "sample"

    report: BoardReport = st.session_state["report"]
    _render_header(report)
    _render_metrics(report)
    _render_charts(report)
    _render_signals(report)
    frame = _render_stock_board(report)
    _render_threads(report)
    _render_footer(report)
    _render_export(report, frame)


if __name__ == "__main__":
    main()
