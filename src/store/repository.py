"""SQLite 仓储层：快照、个股、信号、帖子与提及的读写。

对外接口被 CLI / Web / 报告复用，保证三者看到的是同一份数据。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy import create_engine, desc, func
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import sessionmaker

from src.config import config
from src.contracts import (
    BoardReport,
    MarketSummary,
    PostAnalysis,
    PostData,
    SignalItem,
    StockEvidence,
    StockStat,
    ThreadInfo,
)
from src.store.models import (
    Base,
    MentionRow,
    PostRow,
    SignalRow,
    SnapshotRow,
    SnapshotThreadRow,
    StockDailyRow,
    ThreadRow,
)
from src.utils.logger import logger


def _dumps(value: Any) -> str:
    """JSON 序列化，保留中文。"""
    return json.dumps(value, ensure_ascii=False, default=_json_default)


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat()
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    return str(obj)


def _loads(value: Any, fallback: Any) -> Any:
    if value is None or value == "":
        return fallback
    if isinstance(value, (list, dict)):
        return value
    try:
        parsed = json.loads(value)
        return parsed if parsed is not None else fallback
    except (TypeError, ValueError, json.JSONDecodeError):
        return fallback


def _parse_dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


class Repository:
    """NGAQuant v2 数据仓库。"""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = Path(db_path or config.storage.db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(
            f"sqlite:///{self.db_path}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)

    # ========================================================
    # 写入
    # ========================================================
    def save_threads(self, threads: Sequence[ThreadInfo]) -> int:
        if not threads:
            return 0
        with self.Session() as session:
            count = self._upsert_threads(session, threads)
            session.commit()
            return count

    def _upsert_threads(self, session, threads: Sequence[ThreadInfo]) -> int:
        if not threads:
            return 0
        now = datetime.now()
        rows = [
            {
                "tid": str(t.tid),
                "stid": str(t.stid or config.nga.stid),
                "title": t.title or "",
                "author": t.author or "",
                "author_uid": t.author_uid or "",
                "reply_count": int(t.reply_count or 0),
                "last_post_at": t.last_post_at,
                "url": t.url or "",
                "first_seen_at": now,
                "updated_at": now,
            }
            for t in threads
        ]
        for chunk in _chunks(rows, 200):
            stmt = sqlite_insert(ThreadRow).values(chunk)
            stmt = stmt.on_conflict_do_update(
                index_elements=[ThreadRow.tid],
                set_={
                    "title": stmt.excluded.title,
                    "author": stmt.excluded.author,
                    "author_uid": stmt.excluded.author_uid,
                    "reply_count": stmt.excluded.reply_count,
                    "last_post_at": stmt.excluded.last_post_at,
                    "url": stmt.excluded.url,
                    "updated_at": now,
                },
            )
            session.execute(stmt)
        return len(rows)

    def save_posts(self, analyses: Sequence[PostAnalysis]) -> int:
        """写入帖子、情感和提及；同 pid 覆盖。"""
        if not analyses:
            return 0
        now = datetime.now()
        post_rows: List[Dict[str, Any]] = []
        mention_rows: List[Dict[str, Any]] = []
        post_ids: List[str] = []

        for item in analyses:
            post = item.post
            post_id = str(post.post_id)
            post_ids.append(post_id)
            sentiment = item.sentiment
            post_rows.append(
                {
                    "post_id": post_id,
                    "tid": str(post.tid),
                    "floor": int(post.floor or 0),
                    "author": post.author or "",
                    "author_uid": str(post.author_uid or ""),
                    "content": post.content or "",
                    "timestamp": post.timestamp,
                    "is_main_post": bool(post.is_main_post),
                    "likes": int(post.likes or 0),
                    "sentiment_label": sentiment.label,
                    "sentiment_score": float(sentiment.score),
                    "sentiment_confidence": float(sentiment.confidence),
                    "sentiment_engine": sentiment.engine,
                    "created_at": now,
                }
            )
            for code, count in (item.stock_mentions or {}).items():
                name = (item.stock_names or {}).get(code, code)
                mention_rows.append(
                    {
                        "post_id": post_id,
                        "tid": str(post.tid),
                        "stock_code": str(code),
                        "stock_name": name,
                        "market": "",
                        "count": int(count or 1),
                        "sentiment_score": float(sentiment.score),
                        "sentiment_label": sentiment.label,
                        "is_main_post": bool(post.is_main_post),
                        "author": post.author or "",
                        "mentioned_at": post.timestamp,
                    }
                )

        with self.Session() as session:
            for chunk in _chunks(post_rows, 300):
                stmt = sqlite_insert(PostRow).values(chunk)
                stmt = stmt.on_conflict_do_update(
                    index_elements=[PostRow.post_id],
                    set_={
                        "tid": stmt.excluded.tid,
                        "floor": stmt.excluded.floor,
                        "author": stmt.excluded.author,
                        "author_uid": stmt.excluded.author_uid,
                        "content": stmt.excluded.content,
                        "timestamp": stmt.excluded.timestamp,
                        "is_main_post": stmt.excluded.is_main_post,
                        "likes": stmt.excluded.likes,
                        "sentiment_label": stmt.excluded.sentiment_label,
                        "sentiment_score": stmt.excluded.sentiment_score,
                        "sentiment_confidence": stmt.excluded.sentiment_confidence,
                        "sentiment_engine": stmt.excluded.sentiment_engine,
                    },
                )
                session.execute(stmt)

            for chunk_ids in _chunks(post_ids, 300):
                session.query(MentionRow).filter(MentionRow.post_id.in_(chunk_ids)).delete(
                    synchronize_session=False
                )
            for chunk in _chunks(mention_rows, 300):
                stmt = sqlite_insert(MentionRow).values(chunk)
                stmt = stmt.on_conflict_do_nothing(
                    index_elements=[MentionRow.post_id, MentionRow.stock_code]
                )
                session.execute(stmt)
            session.commit()
        return len(post_rows)

    def save_report(self, report: BoardReport) -> int:
        """写入一次完整分析快照，返回 snapshot_id。"""
        summary = report.summary
        generated_at = report.generated_at or datetime.now()
        with self.Session() as session:
            self._upsert_threads(session, report.threads)

            snapshot = SnapshotRow(
                stid=report.stid,
                generated_at=generated_at,
                total_threads=summary.total_threads,
                total_posts=summary.total_posts,
                analyzed_posts=summary.analyzed_posts,
                unique_authors=summary.unique_authors,
                emotion_index=summary.emotion_index,
                greed_fear=summary.greed_fear,
                avg_sentiment=summary.avg_sentiment,
                dispersion=summary.dispersion,
                bullish_ratio=summary.bullish_ratio,
                bearish_ratio=summary.bearish_ratio,
                neutral_ratio=summary.neutral_ratio,
                distribution_json=_dumps(summary.sentiment_distribution),
                hot_keywords_json=_dumps(summary.hot_keywords),
                notes_json=_dumps(summary.notes),
                meta_json=_dumps(report.meta),
            )
            session.add(snapshot)
            session.flush()

            # 记录本次快照实际覆盖的主题，避免 latest_report 把历史累计主题全带出来
            thread_rows = []
            seen_tids = set()
            for rank, thread in enumerate(report.threads, 1):
                tid = str(thread.tid)
                if tid in seen_tids:
                    continue
                seen_tids.add(tid)
                thread_rows.append(
                    {"snapshot_id": snapshot.id, "tid": tid, "rank": rank}
                )
            if thread_rows:
                session.bulk_insert_mappings(SnapshotThreadRow, thread_rows)

            stock_rows = [
                {
                    "snapshot_id": snapshot.id,
                    "stid": report.stid,
                    "stock_code": stat.code,
                    "stock_name": stat.name,
                    "market": stat.market,
                    "mentions": stat.mentions,
                    "post_count": stat.post_count,
                    "thread_count": stat.thread_count,
                    "unique_authors": stat.unique_authors,
                    "main_post_count": stat.main_post_count,
                    "bullish_posts": stat.bullish_posts,
                    "bearish_posts": stat.bearish_posts,
                    "neutral_posts": stat.neutral_posts,
                    "sentiment": stat.sentiment,
                    "sentiment_confidence": stat.sentiment_confidence,
                    "heat": stat.heat,
                    "score": stat.score,
                    "rank": stat.rank,
                    "trend": stat.trend,
                    "first_seen_at": stat.first_seen_at,
                    "last_seen_at": stat.last_seen_at,
                    "threads_json": _dumps(stat.threads),
                    "evidence_json": _dumps([e.to_dict() for e in stat.evidence]),
                }
                for stat in report.stocks
            ]
            if stock_rows:
                session.bulk_insert_mappings(StockDailyRow, stock_rows)

            signal_rows = [
                {
                    "snapshot_id": snapshot.id,
                    "stid": report.stid,
                    "stock_code": signal.stock_code,
                    "stock_name": signal.stock_name,
                    "market": signal.market,
                    "action": signal.action,
                    "signal_type": signal.signal_type,
                    "score": signal.score,
                    "confidence": signal.confidence,
                    "reason": signal.reason,
                    "risk": signal.risk,
                    "mentions": signal.mentions,
                    "sentiment": signal.sentiment,
                    "heat": signal.heat,
                    "evidence_json": _dumps(signal.evidence),
                    "generated_at": generated_at,
                }
                for signal in report.signals
            ]
            if signal_rows:
                session.bulk_insert_mappings(SignalRow, signal_rows)

            session.commit()
            logger.info(
                f"已保存快照 #{snapshot.id} stid={report.stid} "
                f"股票 {len(stock_rows)} 只 / 信号 {len(signal_rows)} 条"
            )
            return int(snapshot.id)

    # ========================================================
    # 读取
    # ========================================================
    def latest_report(self, stid: Optional[str] = None) -> Optional[BoardReport]:
        stid = str(stid or config.nga.stid)
        with self.Session() as session:
            snapshot = (
                session.query(SnapshotRow)
                .filter(SnapshotRow.stid == stid)
                .order_by(desc(SnapshotRow.generated_at), desc(SnapshotRow.id))
                .first()
            )
            if snapshot is None:
                return None
            stock_rows = (
                session.query(StockDailyRow)
                .filter(StockDailyRow.snapshot_id == snapshot.id)
                .order_by(desc(StockDailyRow.score))
                .all()
            )
            signal_rows = (
                session.query(SignalRow)
                .filter(SignalRow.snapshot_id == snapshot.id)
                .order_by(desc(SignalRow.score), desc(SignalRow.confidence))
                .all()
            )
            threads = self._snapshot_threads(session, snapshot, stid)

        summary = MarketSummary(
            stid=stid,
            generated_at=snapshot.generated_at,
            total_threads=snapshot.total_threads or 0,
            total_posts=snapshot.total_posts or 0,
            analyzed_posts=snapshot.analyzed_posts or 0,
            unique_authors=snapshot.unique_authors or 0,
            emotion_index=snapshot.emotion_index or 50.0,
            greed_fear=snapshot.greed_fear or "中性",
            avg_sentiment=snapshot.avg_sentiment or 0.0,
            dispersion=snapshot.dispersion or 0.0,
            bullish_ratio=snapshot.bullish_ratio or 0.0,
            bearish_ratio=snapshot.bearish_ratio or 0.0,
            neutral_ratio=snapshot.neutral_ratio or 0.0,
            sentiment_distribution=_loads(snapshot.distribution_json, {}),
            hot_keywords=_loads(snapshot.hot_keywords_json, []),
            notes=_loads(snapshot.notes_json, []),
        )
        stocks = [self._stock_from_row(row) for row in stock_rows]
        signals = [self._signal_from_row(row) for row in signal_rows]
        return BoardReport(
            stid=stid,
            generated_at=snapshot.generated_at or datetime.now(),
            summary=summary,
            stocks=stocks,
            signals=signals,
            threads=threads,
            meta=_loads(snapshot.meta_json, {}),
        )

    @staticmethod
    def _stock_from_row(row: StockDailyRow) -> StockStat:
        evidence = []
        for item in _loads(row.evidence_json, []):
            if not isinstance(item, dict):
                continue
            evidence.append(
                StockEvidence(
                    post_id=str(item.get("post_id", "")),
                    tid=str(item.get("tid", "")),
                    floor=int(item.get("floor") or 0),
                    excerpt=str(item.get("excerpt", "")),
                    sentiment=float(item.get("sentiment") or 0.0),
                    label=str(item.get("label", "neutral")),
                    author=str(item.get("author", "")),
                    timestamp=_parse_dt(item.get("timestamp")),
                )
            )
        return StockStat(
            code=row.stock_code,
            name=row.stock_name or row.stock_code,
            market=row.market or "",
            mentions=row.mentions or 0,
            post_count=row.post_count or 0,
            thread_count=row.thread_count or 0,
            unique_authors=row.unique_authors or 0,
            main_post_count=row.main_post_count or 0,
            bullish_posts=row.bullish_posts or 0,
            bearish_posts=row.bearish_posts or 0,
            neutral_posts=row.neutral_posts or 0,
            sentiment=row.sentiment or 0.0,
            sentiment_confidence=row.sentiment_confidence or 0.0,
            heat=row.heat or 0.0,
            score=row.score or 0.0,
            rank=row.rank or 0,
            trend=row.trend or 0.0,
            first_seen_at=row.first_seen_at,
            last_seen_at=row.last_seen_at,
            threads=_loads(row.threads_json, []),
            evidence=evidence,
        )

    @staticmethod
    def _signal_from_row(row: SignalRow) -> SignalItem:
        return SignalItem(
            stock_code=row.stock_code,
            stock_name=row.stock_name or row.stock_code,
            market=row.market or "",
            action=row.action or "观察",
            signal_type=row.signal_type or "",
            score=row.score or 50.0,
            confidence=row.confidence or 0.0,
            reason=row.reason or "",
            risk=row.risk or "",
            mentions=row.mentions or 0,
            sentiment=row.sentiment or 0.0,
            heat=row.heat or 0.0,
            evidence=_loads(row.evidence_json, []),
        )

    def list_signals(self, stid: Optional[str] = None, limit: int = 50) -> List[SignalItem]:
        stid = str(stid or config.nga.stid)
        with self.Session() as session:
            snapshot = (
                session.query(SnapshotRow)
                .filter(SnapshotRow.stid == stid)
                .order_by(desc(SnapshotRow.generated_at), desc(SnapshotRow.id))
                .first()
            )
            if snapshot is None:
                return []
            rows = (
                session.query(SignalRow)
                .filter(SignalRow.snapshot_id == snapshot.id)
                .order_by(desc(SignalRow.score), desc(SignalRow.confidence))
                .limit(limit)
                .all()
            )
        return [self._signal_from_row(row) for row in rows]

    def previous_heat(self, stid: Optional[str] = None, before: Optional[datetime] = None) -> Dict[str, float]:
        """最近一次快照的个股热度，用于计算 trend。"""
        stid = str(stid or config.nga.stid)
        with self.Session() as session:
            query = session.query(SnapshotRow).filter(SnapshotRow.stid == stid)
            if before is not None:
                query = query.filter(SnapshotRow.generated_at < before)
            snapshot = query.order_by(desc(SnapshotRow.generated_at), desc(SnapshotRow.id)).first()
            if snapshot is None:
                return {}
            rows = (
                session.query(StockDailyRow.stock_code, StockDailyRow.heat)
                .filter(StockDailyRow.snapshot_id == snapshot.id)
                .all()
            )
        return {str(code): float(heat or 0.0) for code, heat in rows}

    def history(self, stid: Optional[str] = None, days: int = 30) -> List[Dict[str, Any]]:
        stid = str(stid or config.nga.stid)
        since = datetime.now() - timedelta(days=max(1, days))
        with self.Session() as session:
            rows = (
                session.query(SnapshotRow)
                .filter(SnapshotRow.stid == stid, SnapshotRow.generated_at >= since)
                .order_by(SnapshotRow.generated_at)
                .all()
            )
        return [
            {
                "id": row.id,
                "generated_at": row.generated_at,
                "emotion_index": row.emotion_index,
                "greed_fear": row.greed_fear,
                "total_posts": row.total_posts,
                "analyzed_posts": row.analyzed_posts,
                "bullish_ratio": row.bullish_ratio,
                "bearish_ratio": row.bearish_ratio,
                "neutral_ratio": row.neutral_ratio,
                "dispersion": row.dispersion,
            }
            for row in rows
        ]

    def list_threads(self, stid: Optional[str] = None, limit: int = 100) -> List[ThreadInfo]:
        stid = str(stid or config.nga.stid)
        with self.Session() as session:
            return self._threads(session, stid, limit)

    @staticmethod
    def _thread_info(row: ThreadRow) -> ThreadInfo:
        return ThreadInfo(
            tid=row.tid,
            title=row.title or "",
            author=row.author or "",
            author_uid=row.author_uid or "",
            reply_count=row.reply_count or 0,
            last_post_at=row.last_post_at,
            stid=row.stid,
            url=row.url or "",
        )

    @staticmethod
    def _threads(session, stid: str, limit: int = 100) -> List[ThreadInfo]:
        rows = (
            session.query(ThreadRow)
            .filter(ThreadRow.stid == str(stid))
            .order_by(desc(ThreadRow.last_post_at), desc(ThreadRow.updated_at))
            .limit(limit)
            .all()
        )
        return [Repository._thread_info(row) for row in rows]

    @staticmethod
    def _snapshot_threads(session, snapshot, stid: str) -> List[ThreadInfo]:
        """读取快照关联的主题；旧快照无关联时按时间窗内的帖子反推。"""
        rows = (
            session.query(ThreadRow)
            .join(SnapshotThreadRow, SnapshotThreadRow.tid == ThreadRow.tid)
            .filter(SnapshotThreadRow.snapshot_id == snapshot.id)
            .order_by(SnapshotThreadRow.rank)
            .all()
        )
        if rows:
            return [Repository._thread_info(row) for row in rows]

        meta = _loads(snapshot.meta_json, {})
        hours = int(meta.get("max_hours") or 72)
        generated = snapshot.generated_at or datetime.now()
        cutoff = generated - timedelta(hours=hours)
        tids = [
            row[0]
            for row in session.query(PostRow.tid)
            .filter(PostRow.timestamp >= cutoff)
            .distinct()
            .all()
        ]
        if tids:
            rows = (
                session.query(ThreadRow)
                .filter(ThreadRow.tid.in_(tids))
                .order_by(desc(ThreadRow.last_post_at))
                .all()
            )
            return [Repository._thread_info(row) for row in rows]
        return Repository._threads(session, stid, limit=50)

    def thread_posts(self, tid: str, limit: int = 100) -> List[PostData]:
        with self.Session() as session:
            rows = (
                session.query(PostRow)
                .filter(PostRow.tid == str(tid))
                .order_by(desc(PostRow.floor), desc(PostRow.post_id))
                .limit(limit)
                .all()
            )
        return [
            PostData(
                post_id=row.post_id,
                tid=row.tid,
                floor=row.floor or 0,
                author=row.author or "",
                author_uid=row.author_uid or "",
                content=row.content or "",
                timestamp=row.timestamp,
                is_main_post=bool(row.is_main_post),
                likes=row.likes or 0,
            )
            for row in rows
        ]

    def available_stids(self) -> List[str]:
        with self.Session() as session:
            snapshot_stids = {row[0] for row in session.query(SnapshotRow.stid).distinct().all()}
            thread_stids = {row[0] for row in session.query(ThreadRow.stid).distinct().all()}
        return sorted(snapshot_stids | thread_stids)

    def stats(self) -> Dict[str, Any]:
        with self.Session() as session:
            return {
                "db_path": str(self.db_path),
                "threads": session.query(func.count(ThreadRow.tid)).scalar() or 0,
                "posts": session.query(func.count(PostRow.post_id)).scalar() or 0,
                "mentions": session.query(func.count(MentionRow.id)).scalar() or 0,
                "snapshots": session.query(func.count(SnapshotRow.id)).scalar() or 0,
                "signals": session.query(func.count(SignalRow.id)).scalar() or 0,
                "stids": self.available_stids(),
            }

    def delete_snapshot(self, snapshot_id: int) -> bool:
        """删除一次快照（个股/信号级联删除），用于清理误跑数据。"""
        with self.Session() as session:
            snapshot = session.get(SnapshotRow, int(snapshot_id))
            if snapshot is None:
                return False
            session.query(StockDailyRow).filter(StockDailyRow.snapshot_id == snapshot_id).delete(
                synchronize_session=False
            )
            session.query(SignalRow).filter(SignalRow.snapshot_id == snapshot_id).delete(
                synchronize_session=False
            )
            session.delete(snapshot)
            session.commit()
            return True


def _chunks(items: Sequence[Any], size: int) -> Iterable[Sequence[Any]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]
