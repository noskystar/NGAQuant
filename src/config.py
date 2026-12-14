"""
配置加载模块（v2）
==================

配置优先级：环境变量 > config.yaml > config.example.yaml > 内置默认值。

NGA Cookie 的解析顺序：
    1. 显式传入（CLI --cookie / Web 输入框）
    2. 环境变量 ``NGA_COOKIE``
    3. config.yaml 的 ``nga.cookie``
    4. ``data/nga_cookie.txt``（整行内容，可带 "Cookie:" 前缀）
    5. ``data/cookie.txt``（兼容旧习惯）

Cookie 属于敏感信息，任何日志/报告都不得输出原文。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
LOG_DIR = PROJECT_ROOT / "logs"
OUTPUT_DIR = PROJECT_ROOT / "output"

DEFAULT_STID = "47206901"          # 大时代新板块（原大时代 fid=-7 已关闭）
DEFAULT_BASE_URL = "https://bbs.nga.cn"


# ============================================================
# 子配置
# ============================================================
@dataclass
class LLMConfig:
    """可选 LLM 配置（默认关闭，离线词典引擎即可工作）。"""
    api_key: str = ""
    base_url: str = "https://api.minimaxi.com/v1"
    model: str = "MiniMax-M2.7"
    enabled: bool = False
    timeout: int = 60
    max_retries: int = 2

    @property
    def available(self) -> bool:
        return bool(self.api_key) and self.enabled


@dataclass
class FeishuConfig:
    webhook_url: Optional[str] = None


@dataclass
class NGAConfig:
    """NGA 爬虫配置。"""
    cookie: str = ""
    stid: str = DEFAULT_STID
    base_url: str = DEFAULT_BASE_URL
    request_delay: float = 2.0
    timeout: int = 30
    list_pages: int = 1          # 板块列表默认翻页数
    thread_pages: int = 0        # 0=从最后一页倒序到时间窗（安全上限15页）
    max_threads: int = 40        # 单轮最多分析主题帖数（覆盖板块第一页）
    user_agent: str = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    )


@dataclass
class MonitorConfig:
    default_interval: int = 1800
    emotion_change_threshold: float = 0.15
    max_threads: int = 30


@dataclass
class AnalysisConfig:
    default_max_pages: int = 3
    max_hours: int = 72
    min_confidence: float = 0.3
    min_post_count: int = 2
    top_stocks_limit: int = 20
    top_signals_limit: int = 15
    use_llm: bool = False
    llm_max_chars: int = 4000


@dataclass
class StorageConfig:
    db_path: str = str(DATA_DIR / "ngaquant.db")
    output_dir: str = str(OUTPUT_DIR)


@dataclass
class BacktestConfig:
    initial_capital: float = 100000.0
    commission_rate: float = 0.0003
    slippage: float = 0.001


# ============================================================
# 配置管理器
# ============================================================
class ConfigManager:
    """读取并暴露所有配置。"""

    def __init__(self, config_path: Optional[str] = None):
        self.config_path = Path(config_path) if config_path else PROJECT_ROOT / "config.yaml"
        self.raw_config: Dict[str, Any] = {}
        self._load_config()

        self.llm = self._init_llm_config()
        self.minimax = self.llm  # 向后兼容旧命名
        self.feishu = self._init_feishu_config()
        self.nga = self._init_nga_config()
        self.monitor = self._init_monitor_config()
        self.analysis = self._init_analysis_config()
        self.storage = self._init_storage_config()
        self.backtest = self._init_backtest_config()

    # ---------------- 加载 ----------------
    def _load_config(self) -> None:
        if self.config_path.exists():
            with open(self.config_path, "r", encoding="utf-8") as f:
                self.raw_config = yaml.safe_load(f) or {}
            return
        example_path = PROJECT_ROOT / "config.example.yaml"
        if example_path.exists():
            with open(example_path, "r", encoding="utf-8") as f:
                self.raw_config = yaml.safe_load(f) or {}
        else:
            self.raw_config = {}

    # ---------------- 子配置 ----------------
    def _init_llm_config(self) -> LLMConfig:
        raw = self.raw_config.get("llm") or self.raw_config.get("minimax") or {}
        api_key = os.getenv("MINIMAX_API_KEY") or os.getenv("LLM_API_KEY") or raw.get("api_key", "")
        if isinstance(api_key, str):
            api_key = api_key.strip()
        enabled = os.getenv("NGA_USE_LLM", "").lower() in {"1", "true", "yes"} or bool(raw.get("enabled", False))
        return LLMConfig(
            api_key=api_key or "",
            base_url=raw.get("base_url", "https://api.minimaxi.com/v1"),
            model=raw.get("model", "MiniMax-M2.7"),
            enabled=enabled,
            timeout=int(raw.get("timeout", 60)),
            max_retries=int(raw.get("max_retries", 2)),
        )

    def _init_feishu_config(self) -> FeishuConfig:
        raw = self.raw_config.get("feishu") or {}
        webhook = os.getenv("FEISHU_WEBHOOK") or raw.get("webhook_url")
        return FeishuConfig(webhook_url=webhook)

    def _init_nga_config(self) -> NGAConfig:
        raw = self.raw_config.get("nga") or {}
        stid = str(raw.get("stid") or DEFAULT_STID)
        return NGAConfig(
            cookie=resolve_cookie(raw.get("cookie", "")),
            stid=stid,
            base_url=raw.get("base_url", DEFAULT_BASE_URL),
            request_delay=float(raw.get("request_delay", 2.0)),
            timeout=int(raw.get("timeout", 30)),
            list_pages=int(raw.get("list_pages", 1)),
            thread_pages=int(raw.get("thread_pages", 0)),
            max_threads=int(raw.get("max_threads", 40)),
            user_agent=raw.get("user_agent") or NGAConfig.user_agent,
        )

    def _init_monitor_config(self) -> MonitorConfig:
        raw = self.raw_config.get("monitor") or {}
        return MonitorConfig(
            default_interval=int(raw.get("default_interval", 1800)),
            emotion_change_threshold=float(raw.get("emotion_change_threshold", 0.15)),
            max_threads=int(raw.get("max_threads", 40)),
        )

    def _init_analysis_config(self) -> AnalysisConfig:
        raw = self.raw_config.get("analysis") or {}
        return AnalysisConfig(
            default_max_pages=int(raw.get("default_max_pages", 3)),
            max_hours=int(raw.get("max_hours", 72)),
            min_confidence=float(raw.get("min_confidence", 0.3)),
            min_post_count=int(raw.get("min_post_count", 2)),
            top_stocks_limit=int(raw.get("top_stocks_limit", 20)),
            top_signals_limit=int(raw.get("top_signals_limit", 15)),
            use_llm=bool(raw.get("use_llm", False)),
            llm_max_chars=int(raw.get("llm_max_chars", 4000)),
        )

    def _init_storage_config(self) -> StorageConfig:
        raw = self.raw_config.get("storage") or {}
        return StorageConfig(
            db_path=str(raw.get("db_path") or DATA_DIR / "ngaquant.db"),
            output_dir=str(raw.get("output_dir") or OUTPUT_DIR),
        )

    def _init_backtest_config(self) -> BacktestConfig:
        raw = self.raw_config.get("backtest") or {}
        return BacktestConfig(
            initial_capital=float(raw.get("initial_capital", 100000.0)),
            commission_rate=float(raw.get("commission_rate", 0.0003)),
            slippage=float(raw.get("slippage", 0.001)),
        )

    # ---------------- 校验 ----------------
    def validate(self, require_llm: bool = False) -> List[str]:
        """返回配置问题列表；默认不强制要求 LLM Key。"""
        errors: List[str] = []
        if not self.nga.cookie:
            errors.append(
                "未配置 NGA Cookie（游客无法访问论坛）。请执行 `python cli.py auth` 查看获取方法，"
                "或设置环境变量 NGA_COOKIE / 写入 data/nga_cookie.txt。"
            )
        if require_llm and not self.llm.api_key:
            errors.append("已启用 LLM，但未设置 MINIMAX_API_KEY。")
        return errors

    def as_dict(self) -> Dict[str, Any]:
        """导出可展示的配置（不含敏感字段）。"""
        return {
            "nga": {
                "stid": self.nga.stid,
                "base_url": self.nga.base_url,
                "cookie_configured": bool(self.nga.cookie),
                "request_delay": self.nga.request_delay,
                "list_pages": self.nga.list_pages,
                "thread_pages": self.nga.thread_pages,
                "max_threads": self.nga.max_threads,
            },
            "analysis": self.analysis.__dict__,
            "storage": self.storage.__dict__,
            "llm": {"enabled": self.llm.enabled, "model": self.llm.model, "api_key_configured": bool(self.llm.api_key)},
        }


# ============================================================
# Cookie 工具
# ============================================================
COOKIE_FILES = (
    DATA_DIR / "nga_cookie.txt",
    DATA_DIR / "cookie.txt",
    PROJECT_ROOT / "nga_cookie.txt",
)


def normalize_cookie(raw: str) -> str:
    """把用户粘贴的内容规范成可放进请求头的 Cookie 字符串。"""
    if not raw:
        return ""
    text = raw.strip().replace("\r", "").replace("\n", " ")
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1]
    text = " ".join(text.split())
    # 去掉常见包装符号
    return text.strip().strip("'\"")


def resolve_cookie(explicit: Optional[str] = None, config_cookie: Optional[str] = None) -> str:
    """按优先级解析 Cookie。"""
    candidates = [
        explicit,
        os.getenv("NGA_COOKIE"),
        config_cookie,
    ]
    for candidate in candidates:
        cookie = normalize_cookie(candidate or "")
        if cookie:
            return cookie

    for path in COOKIE_FILES:
        try:
            if path.exists():
                content = path.read_text(encoding="utf-8")
                cookie = normalize_cookie(content)
                if cookie:
                    return cookie
        except OSError:
            continue
    return ""


def save_cookie(cookie: str, path: Optional[Path] = None) -> Path:
    """把 Cookie 写入 data/nga_cookie.txt，并收紧权限（0o600）。"""
    target = path or COOKIE_FILES[0]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(normalize_cookie(cookie) + "\n", encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target


# 全局配置实例（导入时加载）
config = ConfigManager()
