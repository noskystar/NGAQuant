"""SQLAlchemy 表定义（v2）。

设计原则：
    * 快照（snapshots）是不可变的历史记录；个股与信号挂在快照下。
    * 帖子按 pid 全局唯一，便于增量抓取和跨主题去重。
    * 所有 JSON 字段用 TEXT 存，兼容 SQLite 且方便迁移。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class ThreadRow(Base):
    __tablename__ = "threads"

    tid = Column(String(24), primary_key=True)
    stid = Column(String(24), nullable=False, index=True)
    title = Column(Text, nullable=False, default="")
    author = Column(String(120), default="")
    author_uid = Column(String(32), default="")
    reply_count = Column(Integer, default=0)
    last_post_at = Column(DateTime, index=True)
    url = Column(Text, default="")
    first_seen_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class PostRow(Base):
    __tablename__ = "thread_posts"

    post_id = Column(String(32), primary_key=True)
    tid = Column(String(24), nullable=False, index=True)
    floor = Column(Integer, default=0)
    author = Column(String(120), default="")
    author_uid = Column(String(32), default="")
    content = Column(Text, default="")
    timestamp = Column(DateTime, index=True)
    is_main_post = Column(Boolean, default=False)
    likes = Column(Integer, default=0)
    sentiment_label = Column(String(24), default="neutral")
    sentiment_score = Column(Float, default=0.0)
    sentiment_confidence = Column(Float, default=0.0)
    sentiment_engine = Column(String(16), default="lexicon")
    created_at = Column(DateTime, default=datetime.now)


class MentionRow(Base):
    __tablename__ = "post_mentions"
    __table_args__ = (
        UniqueConstraint("post_id", "stock_code", name="uq_mention_post_stock"),
        Index("ix_mention_stock", "stock_code"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    post_id = Column(String(32), nullable=False, index=True)
    tid = Column(String(24), nullable=False, index=True)
    stock_code = Column(String(16), nullable=False)
    stock_name = Column(String(120), default="")
    market = Column(String(8), default="")
    count = Column(Integer, default=1)
    sentiment_score = Column(Float, default=0.0)
    sentiment_label = Column(String(24), default="neutral")
    is_main_post = Column(Boolean, default=False)
    author = Column(String(120), default="")
    mentioned_at = Column(DateTime)


class SnapshotRow(Base):
    __tablename__ = "snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    stid = Column(String(24), nullable=False, index=True)
    generated_at = Column(DateTime, default=datetime.now, index=True)
    total_threads = Column(Integer, default=0)
    total_posts = Column(Integer, default=0)
    analyzed_posts = Column(Integer, default=0)
    unique_authors = Column(Integer, default=0)
    emotion_index = Column(Float, default=50.0)
    greed_fear = Column(String(24), default="中性")
    avg_sentiment = Column(Float, default=0.0)
    dispersion = Column(Float, default=0.0)
    bullish_ratio = Column(Float, default=0.0)
    bearish_ratio = Column(Float, default=0.0)
    neutral_ratio = Column(Float, default=0.0)
    distribution_json = Column(Text, default="{}")
    hot_keywords_json = Column(Text, default="[]")
    notes_json = Column(Text, default="[]")
    meta_json = Column(Text, default="{}")


class SnapshotThreadRow(Base):
    """快照实际覆盖的主题列表（避免把历史累计主题当成当前帖子）。"""

    __tablename__ = "snapshot_threads"
    __table_args__ = (
        UniqueConstraint("snapshot_id", "tid", name="uq_snapshot_thread"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_id = Column(Integer, nullable=False, index=True)
    tid = Column(String(24), nullable=False, index=True)
    rank = Column(Integer, default=0)


class StockDailyRow(Base):
    __tablename__ = "stock_daily"

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_id = Column(Integer, nullable=False, index=True)
    stid = Column(String(24), nullable=False, index=True)
    stock_code = Column(String(16), nullable=False, index=True)
    stock_name = Column(String(120), default="")
    market = Column(String(8), default="")
    mentions = Column(Integer, default=0)
    post_count = Column(Integer, default=0)
    thread_count = Column(Integer, default=0)
    unique_authors = Column(Integer, default=0)
    main_post_count = Column(Integer, default=0)
    bullish_posts = Column(Integer, default=0)
    bearish_posts = Column(Integer, default=0)
    neutral_posts = Column(Integer, default=0)
    sentiment = Column(Float, default=0.0)
    sentiment_confidence = Column(Float, default=0.0)
    heat = Column(Float, default=0.0)
    score = Column(Float, default=0.0)
    rank = Column(Integer, default=0)
    trend = Column(Float, default=0.0)
    first_seen_at = Column(DateTime)
    last_seen_at = Column(DateTime)
    threads_json = Column(Text, default="[]")
    evidence_json = Column(Text, default="[]")


class SignalRow(Base):
    __tablename__ = "signals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    snapshot_id = Column(Integer, nullable=False, index=True)
    stid = Column(String(24), nullable=False, index=True)
    stock_code = Column(String(16), nullable=False, index=True)
    stock_name = Column(String(120), default="")
    market = Column(String(8), default="")
    action = Column(String(16), default="观察")
    signal_type = Column(String(32), default="")
    score = Column(Float, default=50.0)
    confidence = Column(Float, default=0.0)
    reason = Column(Text, default="")
    risk = Column(Text, default="")
    mentions = Column(Integer, default=0)
    sentiment = Column(Float, default=0.0)
    heat = Column(Float, default=0.0)
    evidence_json = Column(Text, default="[]")
    generated_at = Column(DateTime, default=datetime.now, index=True)
