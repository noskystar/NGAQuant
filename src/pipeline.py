"""端到端分析流水线。

CLI、Web、定时任务都调用这里，保证同一套口径：

    抓板块 → 抓楼层 → 情感 → 股票识别 → 聚合 → 信号 → 存档
"""
from __future__ import annotations

import hashlib
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from src.analyzer.aggregator import BoardAggregator
from src.analyzer.sentiment import LLMClient, SentimentEngine
from src.analyzer.signals import generate_signals
from src.analyzer.stock_catalog import StockCatalog
from src.config import config, resolve_cookie
from src.contracts import BoardReport, PostAnalysis, PostData, ThreadInfo
from src.crawler.nga_client import NGACrawler, NGAError
from src.store.repository import Repository
from src.utils.logger import logger

ProgressFn = Callable[[str, int, int, str], None]

# 内容噪声控制：
#   * AI 复盘/助手生成的长文不是散户情绪，直接跳过；
#   * 一帖列出十几只股票的「复盘/荐股清单」不作为个股共识证据；
#   * 完全相同的长文（跨主题搬运）只算一次。
_AI_NOISE_PREFIXES = ("我是AI助手", "AI助手小芸", "以下是AI", "本文由AI", "免责声明：本文由AI")
_MAX_STOCKS_PER_POST = 8


@dataclass
class AnalysisOptions:
    """一次分析的全部参数。"""
    stid: str = ""
    tid: str = ""
    cookie: str = ""
    list_pages: int = 1
    thread_pages: int = 3
    max_threads: int = 30
    max_hours: int = 72
    max_posts: int = 6000
    min_post_count: int = 1
    use_llm: bool = False
    check_login: bool = True
    save: bool = True

    def resolved_stid(self) -> str:
        return str(self.stid or config.nga.stid)

    def resolved_cookie(self) -> str:
        return resolve_cookie(self.cookie, config.nga.cookie)


def _noop_progress(stage: str, done: int, total: int, message: str = "") -> None:
    return None


def compute_thread_weights(
    threads: Sequence[ThreadInfo],
) -> Dict[str, Tuple[int, float]]:
    """按主题回复数计算 ``tid -> (回复数, 权重)``。

    权重 = ``1 + 0.5 * log1p(replies) / log1p(max_replies)``，范围 1.0~1.5。
    楼层越高的主题，其发言在个股/板块情绪统计中权重越高，但不会无限放大。
    """
    max_replies = max((max(0, int(t.reply_count or 0)) for t in threads), default=0)
    denom = math.log1p(max_replies) if max_replies > 0 else 0.0
    result: Dict[str, Tuple[int, float]] = {}
    for thread in threads:
        replies = max(0, int(thread.reply_count or 0))
        ratio = math.log1p(replies) / denom if denom > 0 else 0.0
        result[str(thread.tid)] = (replies, round(1.0 + 0.5 * ratio, 4))
    return result


def build_analyses(
    posts: Sequence[PostData],
    engine: SentimentEngine,
    catalog: StockCatalog,
    progress: ProgressFn = _noop_progress,
    thread_meta: Optional[Dict[str, Tuple[int, float]]] = None,
) -> List[PostAnalysis]:
    """逐帖做情感与股票识别（含 AI 复盘/列表帖/重复长文过滤）。"""
    analyses: List[PostAnalysis] = []
    total = len(posts)
    seen_fingerprints: set[str] = set()
    skipped_ai = skipped_dup = list_posts = 0
    for index, post in enumerate(posts, 1):
        content = (post.content or "").strip()
        if not content:
            continue
        if content.startswith(_AI_NOISE_PREFIXES):
            skipped_ai += 1
            continue
        if len(content) >= 100:
            # 按前 800 字判重：同一篇复盘被搬到多个主题、只改结尾时也能拦住
            normalized = re.sub(r"\s+", "", content)[:800]
            fingerprint = hashlib.sha1(normalized.encode("utf-8")).hexdigest()
            if fingerprint in seen_fingerprints:
                skipped_dup += 1
                continue
            seen_fingerprints.add(fingerprint)

        replies, thread_weight = (thread_meta or {}).get(str(post.tid), (0, 1.0))
        sentiment = engine.analyze(content)
        matches = catalog.match(content)
        if len(matches) > _MAX_STOCKS_PER_POST:
            # 复盘清单：保留宏观情绪，但不把几十只股票都当成“被推荐”
            matches = []
            list_posts += 1
        mentions = {m.code: m.count for m in matches}
        names = {m.code: m.name for m in matches}
        analyses.append(
            PostAnalysis(
                post=post,
                sentiment=sentiment,
                stocks=list(mentions.keys()),
                stock_mentions=mentions,
                stock_names=names,
                thread_reply_count=replies,
                thread_weight=thread_weight,
            )
        )
        if total >= 200 and (index % 50 == 0 or index == total):
            progress("analyze", index, total, "情感 + 股票识别")
    if skipped_ai or skipped_dup or list_posts:
        logger.info(
            f"过滤：AI复盘 {skipped_ai} 帖 / 重复长文 {skipped_dup} 帖 / "
            f"列表帖 {list_posts} 帖（仅计情绪，不计个股）"
        )
    return analyses


def analyze_posts(
    stid: str,
    threads: Sequence[ThreadInfo],
    posts: Sequence[PostData],
    options: AnalysisOptions,
    repo: Optional[Repository] = None,
    progress: ProgressFn = _noop_progress,
) -> BoardReport:
    """对已抓取的帖子做分析并生成报告。"""
    started = time.time()
    catalog = StockCatalog.load()

    llm = None
    use_llm = options.use_llm and bool(config.llm.api_key)
    if options.use_llm and not config.llm.api_key:
        logger.warning("已请求 LLM，但未配置 MINIMAX_API_KEY，自动使用离线词典引擎")
    if use_llm:
        llm = LLMClient(
            api_key=config.llm.api_key,
            base_url=config.llm.base_url,
            model=config.llm.model,
        )
    engine = SentimentEngine(use_llm=use_llm, llm=llm)

    thread_meta = compute_thread_weights(threads)
    analyses = build_analyses(posts, engine, catalog, progress, thread_meta=thread_meta)
    progress("aggregate", 0, 1, "聚合个股与板块情绪")

    repo = repo or (Repository() if options.save else None)
    previous = repo.previous_heat(stid) if repo else {}

    aggregator = BoardAggregator(previous_heat=previous, min_post_count=options.min_post_count)
    report = aggregator.aggregate(stid, analyses, threads=list(threads), generated_at=datetime.now())

    report.stocks = report.stocks[: max(1, int(config.analysis.top_stocks_limit) * 3)]
    report.signals = generate_signals(
        report,
        min_posts=max(5, options.min_post_count + 1),
        top_n=config.analysis.top_signals_limit,
    )

    report.summary.total_threads = len(threads)
    report.summary.total_posts = len(posts)
    report.summary.analyzed_posts = len(analyses)
    report.meta.update(
        {
            "stid": stid,
            "thread_count": len(threads),
            "post_count": len(posts),
            "analyzed_count": len(analyses),
            "engine": "hybrid" if use_llm else "lexicon",
            "llm_used": bool(use_llm),
            "list_pages": options.list_pages,
            "thread_pages": options.thread_pages,
            "max_hours": options.max_hours,
            "duration_sec": round(time.time() - started, 2),
            "generated_at": report.generated_at.isoformat(),
        }
    )

    if repo:
        progress("save", 0, 1, "写入数据库")
        repo.save_threads(threads)
        repo.save_posts(analyses)
        snapshot_id = repo.save_report(report)
        report.meta["snapshot_id"] = snapshot_id

    progress("done", 1, 1, "完成")
    return report


def run_analysis(
    options: AnalysisOptions,
    progress: ProgressFn = _noop_progress,
    repo: Optional[Repository] = None,
) -> BoardReport:
    """完整流程：抓取 + 分析 + 存档。"""
    started = time.time()
    stid = options.resolved_stid()
    cookie = options.resolved_cookie()
    crawler = NGACrawler(cookie=cookie)
    repo = repo or (Repository() if options.save else None)

    if options.check_login:
        progress("auth", 0, 1, "校验 NGA 登录状态")
        ok, message = crawler.check_login()
        if not ok:
            raise NGAError(message)

    # ---------- 单帖模式 ----------
    if options.tid:
        progress("crawl", 0, 1, f"抓取帖子 {options.tid}")
        posts = crawler.get_full_thread(
            options.tid, max_pages=options.thread_pages, max_hours=options.max_hours
        )
        if not posts:
            raise NGAError(f"帖子 {options.tid} 没有可分析的楼层")
        title = next((p.content[:50] for p in posts if p.is_main_post), f"帖子 {options.tid}")
        threads = [
            ThreadInfo(
                tid=str(options.tid),
                title=title,
                author=posts[0].author,
                author_uid=posts[0].author_uid,
                reply_count=len(posts),
                last_post_at=posts[-1].timestamp,
                stid=stid,
                url=f"https://bbs.nga.cn/read.php?tid={options.tid}",
            )
        ]
        return analyze_posts(stid, threads, posts[: options.max_posts], options, repo, progress)

    # ---------- 板块模式 ----------
    progress("crawl", 0, 1, f"抓取板块 {stid} 主题列表")
    threads, posts = crawler.fetch_board(
        stid=stid,
        list_pages=options.list_pages,
        max_threads=options.max_threads,
        thread_pages=options.thread_pages,
        max_hours=options.max_hours,
        progress=lambda done, total, title: progress("crawl", done, total, title),
    )
    if not threads:
        raise NGAError("板块没有抓到主题帖，请检查 Cookie、stid 或稍后重试。")
    if not posts:
        raise NGAError("主题帖没有抓到可分析的楼层（可能全部超出时间范围）。")

    if len(posts) > options.max_posts:
        logger.warning(f"帖子数 {len(posts)} 超过上限，按时间保留最近 {options.max_posts} 条")
        posts = sorted(posts, key=lambda p: p.timestamp or datetime.min)[-options.max_posts :]

    logger.info(f"抓取完成：{len(threads)} 帖 / {len(posts)} 楼，用时 {time.time() - started:.1f}s")
    return analyze_posts(stid, threads, posts, options, repo, progress)
