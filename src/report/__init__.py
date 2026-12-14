"""报告渲染层：只消费 BoardReport，输出 Markdown / 单文件 HTML。"""
from src.report.renderer import (
    ACTION_COLORS,
    ACTION_ORDER,
    DATA_NOTES,
    DISCLAIMER,
    SIGNAL_TYPE_CN,
    render_html,
    render_markdown,
    save_report,
)

__all__ = [
    "ACTION_COLORS",
    "ACTION_ORDER",
    "DATA_NOTES",
    "DISCLAIMER",
    "SIGNAL_TYPE_CN",
    "render_html",
    "render_markdown",
    "save_report",
]
