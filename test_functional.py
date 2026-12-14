#!/usr/bin/env python3
"""离线功能自检（不访问网络、不需要 Cookie）。

用法：
    ./venv/bin/python test_functional.py

覆盖：配置加载、示例报告、情感引擎、股票识别、Markdown/HTML 渲染、SQLite 往返。
任何一项失败都会以非 0 退出。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

PASSED = 0
FAILED = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASSED, FAILED
    if condition:
        PASSED += 1
        print(f"✅ {name}")
    else:
        FAILED += 1
        print(f"❌ {name} {detail}")


def main() -> int:
    print("=" * 62)
    print("NGAQuant v2 离线功能自检")
    print("=" * 62)

    # 1. 配置
    from src.config import config

    check("配置加载", bool(config.nga.stid), f"stid={config.nga.stid}")
    check("板块默认值为 47206901", config.nga.stid == "47206901", config.nga.stid)
    print(f"   Cookie：{'已配置' if config.nga.cookie else '未配置（真实抓取前需配置）'}")

    # 2. 情感引擎
    from src.analyzer.lexicon import score_text
    from src.analyzer.sentiment import SentimentEngine

    bullish = score_text("涨停了，加仓，继续看好，主升浪！")
    bearish = score_text("跌停，割肉，套牢了，别接，赶紧跑。")
    check("看多语句得分为正", bullish.score > 0.2, f"score={bullish.score:.2f}")
    check("看空语句得分为负", bearish.score < -0.2, f"score={bearish.score:.2f}")
    engine = SentimentEngine()
    check("SentimentEngine 离线可用", engine.analyze("利好，业绩超预期").score > 0)

    # 3. 股票识别
    from src.analyzer.stock_catalog import StockCatalog

    catalog = StockCatalog.load()
    check("A 股目录规模", len(catalog) >= 5500, f"{len(catalog)} 只")
    matches = catalog.match("今天贵州茅台600519涨停，宁德时代300750也很强，纳斯达克不考虑")
    codes = {m.code for m in matches}
    check("股票名称识别", "600519" in codes, str(codes))
    check("股票代码识别", "300750" in codes, str(codes))
    check("无股票文本不误报", catalog.match("今天天气不错，出去走走") == [])

    # 4. 示例报告 + 渲染
    from src.demo import build_demo_report
    from src.report.renderer import render_html, render_markdown

    report = build_demo_report()
    check("示例报告个股数", len(report.stocks) >= 5, str(len(report.stocks)))
    check("示例报告信号数", len(report.signals) >= 4, str(len(report.signals)))

    markdown = render_markdown(report)
    check("Markdown 含标题", "# NGAQuant" in markdown)
    check("Markdown 含免责声明", "不构成" in markdown and "投资建议" in markdown)
    html = render_html(report)
    check("HTML 单文件", html.startswith("<!DOCTYPE html>") and "</html>" in html)

    # 5. 存储往返
    from src.store.repository import Repository

    with tempfile.TemporaryDirectory() as tmp:
        repo = Repository(str(Path(tmp) / "selfcheck.db"))
        snapshot_id = repo.save_report(report)
        loaded = repo.latest_report(report.stid)
        check("SQLite 快照写入", snapshot_id > 0, str(snapshot_id))
        check("SQLite 快照读回", loaded is not None and loaded.stid == report.stid)
        check(
            "信号往返一致",
            loaded is not None and len(loaded.signals) == len(report.signals),
        )

    # 6. CLI 可导入
    import cli

    parser = cli.build_parser()
    check("CLI 命令注册", "demo" in parser._subparsers._group_actions[0].choices)  # type: ignore[attr-defined]

    print("-" * 62)
    print(f"结果：{PASSED} 通过 / {FAILED} 失败")
    if FAILED == 0:
        print("🎉 离线功能自检全部通过。真实抓取请先运行：python cli.py auth")
    return 0 if FAILED == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
