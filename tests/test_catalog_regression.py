"""股票目录回归：防止通用词被当成股票别名。"""
from src.analyzer.stock_catalog import StockCatalog


def test_generic_word_is_not_alias():
    catalog = StockCatalog.load()
    # ST发展 曾把「发展」注册成别名，导致 "AI 的发展速度" 误报
    assert catalog.lookup_alias("发展") is None
    assert catalog.match("以 ai 的发展速度，可能下一个十年的王者还没出生呢") == []


def test_st_core_alias_still_works():
    catalog = StockCatalog.load()
    info = catalog.lookup_alias("海王")
    assert info is not None
    assert info.code == "000078"


def test_common_prose_has_no_stock():
    catalog = StockCatalog.load()
    for text in ("今天天气不错", "国际形势复杂", "科技改变生活", "银行网点排队"):
        assert catalog.match(text) == [], text
