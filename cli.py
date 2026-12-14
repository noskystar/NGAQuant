#!/usr/bin/env python3
"""NGAQuant v2 命令行入口。

常用：
    python cli.py auth --cookie 'ngaPassportUid=...; ngaPassportCid=...'
    python cli.py analyze --stid 47206901
    python cli.py report --stid 47206901 --print
    python cli.py signals --stid 47206901
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.config import (  # noqa: E402
    COOKIE_FILES,
    config,
    normalize_cookie,
    resolve_cookie,
    save_cookie,
)
from src.contracts import BoardReport  # noqa: E402
from src.crawler.nga_client import NGAAuthError, NGACrawler, NGAError, NGAParseError  # noqa: E402
from src.pipeline import AnalysisOptions, run_analysis  # noqa: E402
from src.store.repository import Repository  # noqa: E402

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_AUTH = 2
EXIT_PARSE = 3


# ============================================================
# 输出工具
# ============================================================
def _width(text: Any) -> int:
    text = str(text)
    return sum(2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1 for ch in text)


def _pad(text: Any, width: int, align: str = "left") -> str:
    text = str(text)
    gap = max(0, width - _width(text))
    if align == "right":
        return " " * gap + text
    if align == "center":
        left = gap // 2
        return " " * left + text + " " * (gap - left)
    return text + " " * gap


def _print_table(headers: Sequence[str], rows: Sequence[Sequence[Any]], aligns: Sequence[str] = None) -> None:
    aligns = list(aligns or ["left"] * len(headers))
    widths = [_width(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], min(_width(cell), 48))

    def render(row: Sequence[Any]) -> str:
        parts = []
        for i, cell in enumerate(row):
            text = str(cell)
            if _width(text) > 48:
                text = text[: 46] + "…"
            parts.append(_pad(text, widths[i], aligns[i]))
        return "  ".join(parts).rstrip()

    print(render(headers))
    print("  ".join("-" * w for w in widths))
    for row in rows:
        print(render(row))


def _mask(cookie: str) -> str:
    return f"{len(cookie)} 字符（已隐藏）" if cookie else "未配置"


def _save_cookie_file(cookie: str) -> None:
    path = save_cookie(cookie)
    print(f"✅ Cookie 已保存到 {path}（权限 600，不会提交到 git）")


# ============================================================
# 报告渲染（renderer 缺失时降级）
# ============================================================
def _render_markdown(report: BoardReport) -> str:
    try:
        from src.report.renderer import render_markdown

        return render_markdown(report)
    except ImportError:
        return _fallback_markdown(report)


def _fallback_markdown(report: BoardReport) -> str:
    summary = report.summary
    lines = [
        f"# NGAQuant 板块简报（stid={report.stid}）",
        "",
        f"- 生成时间：{report.generated_at:%Y-%m-%d %H:%M}",
        f"- 样本：{summary.analyzed_posts} 楼 / {summary.total_threads} 主题 / {summary.unique_authors} 位作者",
        f"- 情绪指数：{summary.emotion_index:.1f}/100（{summary.greed_fear}）",
        f"- 看涨/看跌/中性：{summary.bullish_ratio:.1%} / {summary.bearish_ratio:.1%} / {summary.neutral_ratio:.1%}",
        "",
        "## 信号",
        "",
    ]
    if report.signals:
        for s in report.signals:
            lines.append(
                f"- **{s.action}** {s.stock_name}({s.stock_code}) "
                f"{s.score:.1f}分/置信{s.confidence:.2f}：{s.reason}"
            )
    else:
        lines.append("- 暂无触发信号")
    lines.extend(["", "## 个股热度", ""])
    for stock in report.stocks[:20]:
        lines.append(
            f"- {stock.rank}. {stock.name}({stock.code}) 提及{stock.post_count}帖/"
            f"作者{stock.unique_authors} 情绪{stock.sentiment:+.2f} 热度{stock.heat:.0f}"
        )
    lines.extend(["", "> 仅为论坛文本统计，不构成投资建议。"])
    return "\n".join(lines)


def _save_report_files(report: BoardReport) -> List[Path]:
    try:
        from src.report.renderer import save_report

        md_path, html_path = save_report(report, out_dir=config.storage.output_dir)
        return [Path(md_path), Path(html_path)]
    except ImportError:
        out_dir = Path(config.storage.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        md_path = out_dir / f"report_{report.stid}_{report.generated_at:%Y%m%d_%H%M%S}.md"
        md_path.write_text(_render_markdown(report), encoding="utf-8")
        return [md_path]


def _print_report(report: BoardReport) -> None:
    summary = report.summary
    print()
    print("=" * 78)
    print(f"📊 板块 {report.stid} | {report.generated_at:%Y-%m-%d %H:%M}")
    print("=" * 78)
    print(
        f"样本：{summary.analyzed_posts} 楼 / {summary.total_threads} 主题 / "
        f"{summary.unique_authors} 位作者    引擎：{report.meta.get('engine', '-')}"
    )
    print(
        f"情绪指数：{summary.emotion_index:.1f}/100 [{summary.greed_fear}]    "
        f"看涨 {summary.bullish_ratio:.0%} / 看跌 {summary.bearish_ratio:.0%} / "
        f"中性 {summary.neutral_ratio:.0%}    分歧 {summary.dispersion:.2f}"
    )
    if summary.notes:
        for note in summary.notes:
            print(f"  · {note}")

    print()
    print("🚦 信号")
    if report.signals:
        rows = [
            [
                s.action,
                s.stock_code,
                s.stock_name,
                f"{s.score:.1f}",
                f"{s.confidence:.2f}",
                s.signal_type,
                s.reason,
            ]
            for s in report.signals
        ]
        _print_table(["动作", "代码", "名称", "分数", "置信", "类型", "理由"], rows)
    else:
        print("  暂无触发信号（样本不足或分歧过大）")

    print()
    print("🔥 个股榜（按综合分，Top 15）")
    rows = []
    for stock in report.stocks[:15]:
        rows.append(
            [
                stock.rank,
                stock.code,
                stock.name,
                stock.post_count,
                stock.unique_authors,
                f"{stock.bullish_posts}/{stock.bearish_posts}",
                f"{stock.sentiment:+.2f}",
                f"{stock.heat:.0f}",
                f"{stock.score:.1f}",
                f"{stock.trend:+.2f}",
            ]
        )
    if rows:
        _print_table(
            ["#", "代码", "名称", "帖数", "作者", "多/空", "情绪", "热度", "综合", "趋势"],
            rows,
            aligns=["right", "left", "left", "right", "right", "center", "right", "right", "right", "right"],
        )
    else:
        print("  未识别到个股")

    print()
    print("⚠️  仅为公开论坛文本统计，不构成投资建议；样本与置信度见上表。")


# ============================================================
# 命令实现
# ============================================================
def _browser_cookie(browser: str) -> str:
    try:
        import browser_cookie3  # type: ignore
    except ImportError as exc:
        raise NGAError(
            "未安装 browser_cookie3。可执行：\n"
            "  ./venv/bin/pip install browser_cookie3\n"
            "或手动复制 Cookie 后使用 --cookie。"
        ) from exc

    funcs = {
        "chrome": browser_cookie3.chrome,
        "edge": getattr(browser_cookie3, "edge", None),
        "firefox": getattr(browser_cookie3, "firefox", None),
        "safari": getattr(browser_cookie3, "safari", None),
    }
    func = funcs.get(browser)
    if func is None:
        raise NGAError(f"不支持的浏览器：{browser}")
    try:
        jar = func(domain_name="nga.cn")
    except Exception as exc:  # Keychain 拒绝 / 数据库被占用
        raise NGAError(
            f"读取 {browser} Cookie 失败：{exc}\n"
            "macOS 会要求钥匙串授权；也可以手动复制 Cookie 后用 --cookie 传入。"
        ) from exc
    cookie = "; ".join(f"{c.name}={c.value}" for c in jar)
    if not cookie:
        raise NGAError(
            f"没有在 {browser} 中找到 nga.cn 的 Cookie。请先在浏览器登录 bbs.nga.cn。"
        )
    return cookie


def cmd_auth(args: argparse.Namespace) -> int:
    cookie = ""
    if args.cookie:
        cookie = normalize_cookie(args.cookie)
    elif args.file:
        cookie = normalize_cookie(Path(args.file).read_text(encoding="utf-8"))
    elif args.from_browser:
        try:
            cookie = _browser_cookie(args.from_browser)
        except NGAError as exc:
            print(f"❌ {exc}")
            return EXIT_AUTH
    else:
        cookie = resolve_cookie(None, config.nga.cookie)

    if not cookie:
        print("未提供 Cookie。NGA 已禁止游客访问（ERROR:15），必须使用登录态。")
        print("")
        print("获取步骤：")
        print("  1. 浏览器登录 https://bbs.nga.cn")
        print("  2. F12 → Network → 刷新 → 点任意请求 → 复制 Request Headers 的 Cookie")
        print("  3. 执行：")
        print("     python cli.py auth --cookie 'ngaPassportUid=...; ngaPassportCid=...'")
        print("")
        print("也可以把 Cookie 整行写入以下任一文件：")
        for path in COOKIE_FILES:
            print(f"  - {path}")
        print("详见 docs/COOKIE_SETUP.md")
        return EXIT_AUTH

    print(f"Cookie：{_mask(cookie)}")
    crawler = NGACrawler(cookie=cookie)
    ok, message = crawler.check_login()
    if not ok:
        print(f"❌ {message}")
        return EXIT_AUTH

    print(f"✅ {message}")
    if args.save:
        _save_cookie_file(cookie)
    return EXIT_OK


def cmd_board(args: argparse.Namespace) -> int:
    crawler = NGACrawler(cookie=resolve_cookie(args.cookie, config.nga.cookie))
    try:
        for page in range(1, max(1, args.pages) + 1):
            threads = crawler.get_thread_list(args.stid, page)
            if not threads:
                break
            rows = [
                [
                    t.tid,
                    t.title,
                    t.author,
                    t.reply_count,
                    t.last_post_at.strftime("%m-%d %H:%M") if t.last_post_at else "-",
                ]
                for t in threads
            ]
            if page == 1:
                _print_table(
                    ["tid", "标题", "作者", "回复", "最后回复"],
                    rows,
                    aligns=["left", "left", "left", "right", "left"],
                )
            else:
                for row in rows:
                    print("  ".join(str(c) for c in row))
            print(f"-- 第 {page} 页：{len(threads)} 帖")
        return EXIT_OK
    except NGAAuthError as exc:
        print(f"❌ {exc}")
        return EXIT_AUTH
    except NGAError as exc:
        print(f"❌ {exc}")
        return EXIT_PARSE


def _options_from_args(args: argparse.Namespace) -> AnalysisOptions:
    return AnalysisOptions(
        stid=args.stid,
        tid=getattr(args, "tid", "") or "",
        cookie=getattr(args, "cookie", "") or "",
        list_pages=args.list_pages,
        thread_pages=args.thread_pages,
        max_threads=args.max_threads,
        max_hours=args.hours,
        max_posts=args.max_posts,
        min_post_count=args.min_posts,
        use_llm=args.use_llm,
        check_login=not getattr(args, "no_check", False),
        save=not getattr(args, "no_save", False),
    )


def _progress(stage: str, done: int, total: int, message: str) -> None:
    labels = {
        "auth": "鉴权",
        "crawl": "抓取",
        "analyze": "分析",
        "aggregate": "聚合",
        "save": "存储",
        "done": "完成",
    }
    label = labels.get(stage, stage)
    if stage == "crawl":
        text = f"[{label}] {done}/{total} {message[:40]}"
    elif stage == "analyze" and total:
        text = f"[{label}] {done}/{total} {message}"
    else:
        text = f"[{label}] {message}"
    print(f"\r{text:<70}", end="", flush=True)
    if stage in {"done"}:
        print()


def cmd_analyze(args: argparse.Namespace) -> int:
    options = _options_from_args(args)
    try:
        report = run_analysis(options, progress=_progress)
    except NGAAuthError as exc:
        print(f"\n❌ 鉴权失败：{exc}")
        return EXIT_AUTH
    except NGAParseError as exc:
        print(f"\n❌ 解析失败：{exc}")
        return EXIT_PARSE
    except NGAError as exc:
        print(f"\n❌ {exc}")
        return EXIT_ERROR

    _print_report(report)

    if not args.no_report:
        paths = _save_report_files(report)
        for path in paths:
            print(f"💾 报告：{path}")
    return EXIT_OK


def _repo(args: argparse.Namespace) -> Repository:
    return Repository(config.storage.db_path)


def cmd_report(args: argparse.Namespace) -> int:
    repo = _repo(args)
    report = repo.latest_report(args.stid)
    if report is None:
        print(f"没有找到 stid={args.stid} 的历史快照，请先运行 python cli.py analyze")
        return EXIT_ERROR

    if args.print:
        print(_render_markdown(report))
    else:
        print(f"📊 stid={report.stid} 最新快照：{report.generated_at:%Y-%m-%d %H:%M}")
        print(
            f"情绪 {report.summary.emotion_index:.1f}（{report.summary.greed_fear}） | "
            f"{report.summary.analyzed_posts} 楼 | 信号 {len(report.signals)} 条"
        )
    paths = _save_report_files(report)
    for path in paths:
        print(f"💾 {path}")
    return EXIT_OK


def cmd_signals(args: argparse.Namespace) -> int:
    repo = _repo(args)
    signals = repo.list_signals(args.stid, limit=args.limit)
    if not signals:
        print("暂无信号，请先运行 python cli.py analyze")
        return EXIT_OK
    rows = [
        [s.action, s.stock_code, s.stock_name, f"{s.score:.1f}", f"{s.confidence:.2f}", s.signal_type, s.reason]
        for s in signals
    ]
    _print_table(["动作", "代码", "名称", "分数", "置信", "类型", "理由"], rows)
    print()
    for s in signals[:5]:
        print(f"• {s.stock_name}({s.stock_code}) 风险：{s.risk}")
    return EXIT_OK


def cmd_history(args: argparse.Namespace) -> int:
    repo = _repo(args)
    history = repo.history(args.stid, days=args.days)
    if not history:
        print("暂无历史快照")
        return EXIT_OK
    rows = [
        [
            item["generated_at"].strftime("%m-%d %H:%M") if item["generated_at"] else "-",
            f"{item['emotion_index']:.1f}",
            item["greed_fear"],
            item["analyzed_posts"],
            f"{item['bullish_ratio']:.0%}",
            f"{item['bearish_ratio']:.0%}",
        ]
        for item in history
    ]
    _print_table(["时间", "情绪", "状态", "样本", "看涨", "看跌"], rows, aligns=["left", "right", "left", "right", "right", "right"])
    return EXIT_OK


def cmd_stats(args: argparse.Namespace) -> int:
    stats = _repo(args).stats()
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return EXIT_OK


def cmd_export(args: argparse.Namespace) -> int:
    repo = _repo(args)
    report = repo.latest_report(args.stid)
    if report is None:
        print("没有可导出的快照")
        return EXIT_ERROR
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{report.generated_at:%Y%m%d_%H%M%S}"

    stocks_path = out_dir / f"stocks_{report.stid}_{stamp}.csv"
    with open(stocks_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["排名", "代码", "名称", "市场", "提及帖数", "独立作者", "主楼提及",
             "看多", "看空", "中性", "净情绪", "热度", "综合分", "趋势"]
        )
        for s in report.stocks:
            writer.writerow(
                [s.rank, s.code, s.name, s.market, s.post_count, s.unique_authors,
                 s.main_post_count, s.bullish_posts, s.bearish_posts, s.neutral_posts,
                 round(s.sentiment, 4), round(s.heat, 2), round(s.score, 2), round(s.trend, 4)]
            )

    signals_path = out_dir / f"signals_{report.stid}_{stamp}.csv"
    with open(signals_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["动作", "代码", "名称", "类型", "分数", "置信度", "理由", "风险"])
        for s in report.signals:
            writer.writerow([s.action, s.stock_code, s.stock_name, s.signal_type,
                             round(s.score, 2), round(s.confidence, 4), s.reason, s.risk])

    json_path = out_dir / f"report_{report.stid}_{stamp}.json"
    json_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"💾 {stocks_path}")
    print(f"💾 {signals_path}")
    print(f"💾 {json_path}")
    return EXIT_OK


def cmd_monitor(args: argparse.Namespace) -> int:
    options = _options_from_args(args)
    notifier = None
    if config.feishu.webhook_url:
        from src.notifier.feishu import FeishuNotifier

        notifier = FeishuNotifier(config.feishu.webhook_url)

    interval = max(60, args.interval or config.monitor.default_interval)
    print(f"开始监控 stid={options.resolved_stid()}，间隔 {interval}s（Ctrl-C 退出）")
    while True:
        try:
            report = run_analysis(options, progress=_progress)
            _print_report(report)
            paths = _save_report_files(report)
            print(f"💾 报告：{paths[0]}")
            if notifier and report.signals:
                markdown = _render_markdown(report)
                sent = notifier.send_markdown(
                    f"NGAQuant {report.stid} 情绪 {report.summary.emotion_index:.0f}",
                    markdown[:4000],
                )
                print(f"飞书推送：{'成功' if sent else '失败'}")
        except KeyboardInterrupt:
            print("\n已退出监控")
            return EXIT_OK
        except NGAError as exc:
            print(f"\n❌ {exc}")
            if isinstance(exc, NGAAuthError):
                return EXIT_AUTH
        if args.once:
            return EXIT_OK
        print(f"\n⏳ {interval}s 后再次运行…")
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\n已退出监控")
            return EXIT_OK


def cmd_demo(args: argparse.Namespace) -> int:
    """不联网生成示例报告，用于预览指标和验证安装。"""
    from src.demo import build_demo_report

    report = build_demo_report(args.stid)
    _print_report(report)
    paths = _save_report_files(report)
    for path in paths:
        print(f"💾 示例报告：{path}")
    if args.save:
        repo = _repo(args)
        snapshot_id = repo.save_report(report)
        print(f"💾 已写入示例快照 #{snapshot_id}（python cli.py report 可重新生成）")
    print("ℹ️  示例数据仅用于预览，不代表真实行情。")
    return EXIT_OK


def cmd_web(args: argparse.Namespace) -> int:
    print("启动 Web 仪表盘：")
    print("  ./venv/bin/streamlit run web/app.py")
    print("默认浏览器打开 http://localhost:8501")
    return EXIT_OK


# ============================================================
# 参数
# ============================================================
def _add_analysis_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--stid", default=config.nga.stid, help=f"板块 ID（默认 {config.nga.stid}）")
    parser.add_argument("--tid", default="", help="只分析单个主题帖（可选）")
    parser.add_argument("--cookie", default="", help="NGA Cookie（也可用 NGA_COOKIE / data/nga_cookie.txt）")
    parser.add_argument("--list-pages", type=int, default=config.nga.list_pages, help="板块列表抓取页数")
    parser.add_argument("--thread-pages", type=int, default=config.nga.thread_pages,
                        help="每个主题帖倒序抓取页数；0=一直翻到时间窗边界（安全上限15页）")
    parser.add_argument("--max-threads", type=int, default=config.nga.max_threads, help="最多分析主题帖数")
    parser.add_argument("--hours", type=int, default=config.analysis.max_hours, help="只分析最近 N 小时（0=不限）")
    parser.add_argument("--max-posts", type=int, default=6000, help="最多分析楼层数")
    parser.add_argument("--min-posts", type=int, default=config.analysis.min_post_count, help="个股最少提及帖数")
    parser.add_argument("--use-llm", action="store_true", help="启用 LLM 增强（需 MINIMAX_API_KEY）")
    parser.add_argument("--no-save", action="store_true", help="不写数据库")
    parser.add_argument("--no-check", action="store_true", help="跳过登录预检")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ngaquant",
        description="NGAQuant v2 - NGA 板块散户情绪与个股共识雷达",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例：
  python cli.py auth --cookie 'ngaPassportUid=...; ngaPassportCid=...'
  python cli.py analyze --hours 72 --max-threads 30
  python cli.py report --print
  python cli.py signals
  python cli.py monitor --interval 1800
""",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_auth = sub.add_parser("auth", help="校验 / 保存 NGA Cookie")
    p_auth.add_argument("--cookie", default="", help="Cookie 字符串")
    p_auth.add_argument("--file", default="", help="从文件读取 Cookie")
    p_auth.add_argument("--from-browser", default="", choices=["", "chrome", "edge", "firefox", "safari"],
                        help="尝试从浏览器读取（需 browser_cookie3）")
    p_auth.add_argument("--save", dest="save", action="store_true", default=True, help="校验成功后保存到 data/nga_cookie.txt")
    p_auth.add_argument("--no-save", dest="save", action="store_false", help="不保存")
    p_auth.set_defaults(func=cmd_auth)

    p_board = sub.add_parser("board", help="列出板块主题帖")
    p_board.add_argument("--stid", default=config.nga.stid)
    p_board.add_argument("--cookie", default="")
    p_board.add_argument("--pages", type=int, default=1)
    p_board.set_defaults(func=cmd_board)

    p_analyze = sub.add_parser("analyze", help="抓取 + 分析 + 出报告")
    _add_analysis_args(p_analyze)
    p_analyze.add_argument("--no-report", action="store_true", help="不写 Markdown/HTML 文件")
    p_analyze.set_defaults(func=cmd_analyze)

    p_report = sub.add_parser("report", help="用最新快照生成报告")
    p_report.add_argument("--stid", default=config.nga.stid)
    p_report.add_argument("--print", action="store_true", help="直接打印 Markdown")
    p_report.set_defaults(func=cmd_report)

    p_signals = sub.add_parser("signals", help="查看最新信号")
    p_signals.add_argument("--stid", default=config.nga.stid)
    p_signals.add_argument("--limit", type=int, default=20)
    p_signals.set_defaults(func=cmd_signals)

    p_history = sub.add_parser("history", help="查看情绪历史")
    p_history.add_argument("--stid", default=config.nga.stid)
    p_history.add_argument("--days", type=int, default=30)
    p_history.set_defaults(func=cmd_history)

    p_stats = sub.add_parser("stats", help="数据库统计")
    p_stats.add_argument("--stid", default=config.nga.stid)
    p_stats.set_defaults(func=cmd_stats)

    p_export = sub.add_parser("export", help="导出 CSV/JSON")
    p_export.add_argument("--stid", default=config.nga.stid)
    p_export.add_argument("--out", default=config.storage.output_dir)
    p_export.set_defaults(func=cmd_export)

    p_monitor = sub.add_parser("monitor", help="定时监控 + 飞书推送")
    _add_analysis_args(p_monitor)
    p_monitor.add_argument("--interval", type=int, default=config.monitor.default_interval)
    p_monitor.add_argument("--once", action="store_true")
    p_monitor.set_defaults(func=cmd_monitor)

    p_web = sub.add_parser("web", help="启动 Web 仪表盘")
    p_web.set_defaults(func=cmd_web)

    p_demo = sub.add_parser("demo", help="生成内置示例报告（无需 Cookie）")
    p_demo.add_argument("--stid", default=config.nga.stid)
    p_demo.add_argument("--save", action="store_true", help="同时写入数据库")
    p_demo.set_defaults(func=cmd_demo)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\n已中断")
        return 130
    except NGAAuthError as exc:
        print(f"❌ 鉴权失败：{exc}")
        return EXIT_AUTH
    except NGAParseError as exc:
        print(f"❌ 解析失败：{exc}")
        return EXIT_PARSE
    except NGAError as exc:
        print(f"❌ {exc}")
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
