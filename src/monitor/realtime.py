"""定时监控（v2）。

旧版直接轮询单个 tid；v2 改为复用 pipeline 的板块分析，并在出现新信号时
通过飞书推送。CLI 的 ``monitor`` 命令也调用这里，避免两套逻辑。
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Callable, Optional

from src.config import config
from src.contracts import BoardReport
from src.notifier.feishu import FeishuNotifier
from src.pipeline import AnalysisOptions, run_analysis
from src.utils.logger import logger


class BoardMonitor:
    """按固定间隔分析板块，可选推送飞书。"""

    def __init__(
        self,
        options: AnalysisOptions,
        interval: Optional[int] = None,
        notifier: Optional[FeishuNotifier] = None,
        on_report: Optional[Callable[[BoardReport], None]] = None,
    ) -> None:
        self.options = options
        self.interval = max(60, int(interval or config.monitor.default_interval))
        self.notifier = notifier
        self.on_report = on_report
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self.last_report: Optional[BoardReport] = None

    # ---------------- 单次 ----------------
    def run_once(self) -> BoardReport:
        report = run_analysis(self.options)
        self.last_report = report
        logger.info(
            f"监控快照 stid={report.stid} 情绪={report.summary.emotion_index:.1f} "
            f"信号={len(report.signals)}"
        )
        if self.on_report:
            self.on_report(report)
        if self.notifier and report.signals:
            markdown = self._render(report)
            self.notifier.send_markdown(
                f"NGAQuant {report.stid} 情绪 {report.summary.emotion_index:.0f}",
                markdown[:4000],
            )
        return report

    @staticmethod
    def _render(report: BoardReport) -> str:
        try:
            from src.report.renderer import render_markdown

            return render_markdown(report)
        except ImportError:
            return f"stid={report.stid} 情绪指数 {report.summary.emotion_index:.1f}"

    # ---------------- 循环 ----------------
    def _loop(self, once: bool = False) -> None:
        while self._running:
            try:
                self.run_once()
            except Exception as exc:  # 单次失败不应终止监控
                logger.error(f"监控轮次失败：{exc}")
            if once:
                break
            for _ in range(self.interval):
                if not self._running:
                    break
                time.sleep(1)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=5)

    def run_forever(self) -> None:
        self._running = True
        self._loop()


class ThreadMonitor(BoardMonitor):
    """兼容旧名字：单帖监控。"""

    def __init__(self, tid: str, interval: int = 1800, **kwargs):
        options = AnalysisOptions(tid=str(tid), thread_pages=3, max_hours=72)
        super().__init__(options, interval=interval, **kwargs)
