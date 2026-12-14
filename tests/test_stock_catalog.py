# 单元测试 - 全量股票目录与字典树匹配
"""覆盖 StockCatalog 的核心行为：目录规模、最长匹配、防误报、拼音/别名、
ST/北交所代码、歧义消解以及性能 smoke。

测试全部离线，只读仓库里的 data/a_stock_list.csv。
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest
from pypinyin import Style, lazy_pinyin

from src.analyzer.stock_catalog import (
    DEFAULT_CSV_PATH,
    MANUAL_PINYIN,
    StockCatalog,
    StockInfo,
    StockMatch,
)


@pytest.fixture(scope="module")
def catalog() -> StockCatalog:
    return StockCatalog.load()


def _initials(name: str) -> str:
    """测试侧独立实现的首字母缩写（不复用被测模块的内部函数）。"""
    parts = lazy_pinyin(name, style=Style.FIRST_LETTER)
    return "".join(
        ch.upper()
        for part in parts if part
        for ch in part
        if ch.isascii() and ch.isalnum()
    )


# ============================================================
# 目录构建
# ============================================================
def test_catalog_has_full_a_share_list(catalog: StockCatalog) -> None:
    """目录必须是全量 A 股（>= 5500），而不是旧的 115 只手工字典。"""
    assert len(catalog) >= 5500
    assert catalog.get("600519") is not None
    assert catalog.get("000001") is not None       # 平安银行
    assert catalog.get("920000") is not None       # 北交所新号段
    # CSV 行数（不含表头）应与目录规模同量级
    with DEFAULT_CSV_PATH.open("r", encoding="utf-8-sig") as fh:
        rows = sum(1 for _ in fh) - 1
    assert len(catalog) >= rows


def test_stock_info_fields(catalog: StockCatalog) -> None:
    info = catalog.get("600519")
    assert isinstance(info, StockInfo)
    assert info.name == "贵州茅台"
    assert info.market == "SH"
    assert info.pinyin == "guizhoumaotai"
    assert "茅台" in info.aliases
    # frozen dataclass：不可变
    with pytest.raises(Exception):
        info.name = "x"  # type: ignore[misc]


def test_load_is_cached_and_cwd_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重复 load 不重复构建；且不依赖当前工作目录。"""
    assert StockCatalog.load() is StockCatalog.load()

    monkeypatch.chdir(tmp_path)
    reloaded = StockCatalog.load()
    assert len(reloaded) >= 5500


def test_load_missing_csv_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        StockCatalog.load(str(tmp_path / "no_such_file.csv"))


def test_json_alias_file_is_optional(tmp_path: Path) -> None:
    """data/stock_aliases.json 不存在时不报错，存在时补充别名。"""
    import json

    csv_path = tmp_path / "stocks.csv"
    csv_path.write_text(
        "code,name,market\n600001,测试股份,SH\n600002,样例科技,SH\n000528,柳工,SZ\n",
        encoding="utf-8",
    )
    (tmp_path / "stock_aliases.json").write_text(
        json.dumps({"测试别名": "600001"}, ensure_ascii=False), encoding="utf-8"
    )
    small = StockCatalog.load(str(csv_path))
    assert len(small) >= 3
    assert [m.code for m in small.match("测试别名")] == ["600001"]
    # 2 字规范名不进字典树
    assert small.match("柳工机械") == []


# ============================================================
# 匹配规则
# ============================================================
def test_match_alias_and_code_aggregated(catalog: StockCatalog) -> None:
    """别名 + 代码命中同一只股票时聚合成一条，count 为总出现次数。"""
    text = "今天茅台和宁德时代都涨了，600519涨停"
    matches = {m.code: m for m in catalog.match(text)}
    assert set(matches) >= {"600519", "300750"}

    maotai = matches["600519"]
    assert isinstance(maotai, StockMatch)
    assert (maotai.name, maotai.market) == ("贵州茅台", "SH")
    assert maotai.count == 2                     # 茅台 + 600519
    assert set(maotai.matched) == {"茅台", "600519"}

    ningde = matches["300750"]
    assert (ningde.name, ningde.market) == ("宁德时代", "SZ")
    assert ningde.count == 1
    assert ningde.matched == ["宁德时代"]


def test_longest_name_wins(catalog: StockCatalog) -> None:
    """长名优先：中国建筑 不能被更短的别名抢走，美的集团 优先于 美的。"""
    matches = catalog.match("中国建筑和中国中铁")
    by_code = {m.code: (m.name, m.count) for m in matches}
    assert by_code == {"601668": ("中国建筑", 1), "601390": ("中国中铁", 1)}

    # 长名整体命中，不会再额外拆出一个短别名
    maotai = catalog.match("贵州茅台")[0]
    assert maotai.count == 1
    assert maotai.matched == ["贵州茅台"]

    meidi = catalog.match("美的集团和美的")
    assert len(meidi) == 1
    assert meidi[0].code == "000333"
    assert meidi[0].count == 2
    assert meidi[0].matched == ["美的集团", "美的"]


def test_two_char_names_do_not_auto_match(catalog: StockCatalog) -> None:
    """2 字规范名（柳工）不进入字典树；普通文本也不能误判成股票。"""
    assert catalog.get("000528").name == "柳工"
    assert catalog.match("柳工机械") == []
    assert catalog.match("今天天气不错") == []
    assert catalog.match("我觉得大盘要涨了") == []


def test_code_boundaries(catalog: StockCatalog) -> None:
    """6 位代码前后不能紧邻数字。"""
    assert catalog.match_codes("1600519") == []
    assert catalog.match_codes("6005190") == []
    assert [m.code for m in catalog.match_codes("你好，600519。")] == ["600519"]
    assert catalog.match("今天600519涨停了，002594也不错") != []


def test_pinyin_abbreviation(catalog: StockCatalog) -> None:
    """人工拼音缩写优先，且大小写敏感。"""
    matches = {m.code: m for m in catalog.match("ZSYH和NDSD都涨了，BYD也不错")}
    assert set(matches) >= {"600036", "300750", "002594"}
    assert matches["600036"].name == "招商银行"
    assert matches["300750"].name == "宁德时代"
    assert matches["002594"].name == "比亚迪"
    # 小写不匹配（区分大小写）
    assert catalog.match("zsyh和ndsd") == []
    # 普通英文单词不应命中
    assert catalog.match("THE ALL IN") == []


def test_ambiguous_abbreviation_dropped(catalog: StockCatalog) -> None:
    """自动生成的缩写一旦对应多只股票就必须整体丢弃。"""
    manual = {key.upper() for key in MANUAL_PINYIN}
    by_abbr: dict[str, set[str]] = {}
    for info in catalog:
        abbr = _initials(info.name)
        if len(abbr) >= 3:
            by_abbr.setdefault(abbr, set()).add(info.code)

    candidates = [
        abbr for abbr, codes in by_abbr.items()
        if len(codes) > 1 and abbr not in manual
    ]
    assert candidates, "全量目录里应当存在歧义缩写，用于验证丢弃逻辑"

    for abbr in candidates[:5]:
        assert catalog.match(abbr) == [], f"{abbr} 有歧义却被匹配"
        # 该缩写的来源股票确实在目录里
        assert all(catalog.get(code) is not None for code in by_abbr[abbr])


def test_st_names(catalog: StockCatalog) -> None:
    """ST 名保留匹配，同时支持去掉前缀后的核心名。"""
    expected = "000078"  # ST海王
    for text in ("*ST海王涨停", "ST海王涨停", "海王涨停了"):
        matches = catalog.match(text)
        assert [m.code for m in matches] == [expected], text
        assert matches[0].name == "ST海王"

    chenming = catalog.match("ST晨鸣涨停")
    assert [m.code for m in chenming] == ["000488"]
    assert chenming[0].name == "ST晨鸣"


def test_market_state_prefix_normalized(catalog: StockCatalog) -> None:
    """XD/XR/DR 等临时前缀必须归一化，不能把 中国银行 变成 中国银。"""
    for code, expected in {
        "601988": "中国银行",
        "601328": "交通银行",
        "601658": "邮储银行",
    }.items():
        assert catalog.get(code).name == expected
    assert [i.name for i in catalog if i.name.startswith(("XD", "XR", "DR"))] == []

    matches = {m.code: m for m in catalog.match("中国银行和交通银行都涨了")}
    assert {"601988", "601328"} <= set(matches)
    assert catalog.lookup_alias("中行").code == "601988"
    assert catalog.lookup_alias("交行").code == "601328"
    assert catalog.lookup_alias("邮储").code == "601658"


def test_beijing_exchange_920(catalog: StockCatalog) -> None:
    matches = catalog.match("北交所920000涨停")
    target = next(m for m in matches if m.code == "920000")
    assert target.name == "安徽凤凰"
    assert target.market == "BJ"


def test_overseas_market(catalog: StockCatalog) -> None:
    matches = {m.code: m for m in catalog.match("腾讯和阿里都涨了，英伟达也涨")}
    assert matches["00700"].market == "HK"
    assert matches["09988"].market == "HK"
    assert matches["NVDA"].market == "US"


def test_search(catalog: StockCatalog) -> None:
    assert catalog.search("茅台")[0].code == "600519"
    assert catalog.search("600519")[0].code == "600519"
    assert catalog.search("GZMT")[0].code == "600519"
    assert catalog.search("zsyh")[0].code == "600036"
    assert catalog.search("6005", limit=5)
    assert catalog.search("zzzzzzzz") == []
    assert catalog.search("贵州茅台", limit=1)[0].name == "贵州茅台"


def test_get_and_lookup_alias(catalog: StockCatalog) -> None:
    assert catalog.get("000002").name == "万科A"
    assert catalog.get("999999") is None
    assert catalog.lookup_alias("招行").code == "600036"
    assert catalog.lookup_alias("600036").name == "招商银行"
    assert catalog.lookup_alias("不存在") is None


# ============================================================
# 性能 smoke（断言放宽，只防明显退化）
# ============================================================
def test_performance_smoke(catalog: StockCatalog, tmp_path: Path) -> None:
    text = (
        "今天大盘高开低走，茅台和宁德时代都涨了，600519涨停，002594也不错。"
        "中国建筑、中国中铁、中国交建三大基建央企集体异动，ZSYH和NDSD出现资金流入。"
        "半导体方面中芯国际、海光信息、北方华创走强，光伏隆基绿能、通威股份、阳光电源反弹。"
        "港股腾讯00700、阿里09988、美团03690、小米01810普涨，美股英伟达NVDA、特斯拉TSLA创新高。"
        "医药恒瑞医药、迈瑞医疗、药明康德震荡，银行招商银行、工商银行、建设银行护盘。"
    )
    text = (text * 4)[:500]
    assert len(text) == 500

    start = time.perf_counter()
    for _ in range(5):
        catalog.match(text)
    avg = (time.perf_counter() - start) / 5
    assert avg < 0.05, f"500 字文本匹配过慢: {avg * 1000:.2f}ms"

    # 全量构建（拷贝到临时目录，避免命中缓存）
    tmp_csv = tmp_path / "a_stock_list.csv"
    shutil.copyfile(DEFAULT_CSV_PATH, tmp_csv)
    start = time.perf_counter()
    fresh = StockCatalog.load(str(tmp_csv))
    build = time.perf_counter() - start
    assert build < 2.0, f"全量目录构建过慢: {build:.2f}s"
    assert len(fresh) >= 5500
