# 单元测试 - 股票提取
import pytest
from src.analyzer.stock_extractor import (
    ALL_STOCKS,
    PINYIN_DICT,
    Stock,
    analyze_stock_mentions,
    clean_text,
    extract_stock_codes,
    extract_stock_names,
    extract_stocks,
    get_stock_by_alias,
    get_stock_dict,
)

class TestStockExtractor:
    """测试股票提取"""
    
    def test_extract_stock_code_by_digit(self):
        """测试提取6位数字股票代码"""
        text = "今天600519涨停了，002594也不错"
        stocks = extract_stocks(text, search_pinyin=False)
        codes = [s.code for s in stocks]
        assert "600519" in codes
        assert "002594" in codes
    
    def test_extract_stock_by_code_and_name(self):
        """测试通过代码+名称提取（贵州茅台=600519, 比亚迪=002594）"""
        text = "贵州茅台600519涨停，比亚迪002594也涨停"
        stocks = extract_stocks(text, search_pinyin=False)
        codes = [s.code for s in stocks]
        names = [s.name for s in stocks]
        assert "600519" in codes
        assert "002594" in codes
        assert "贵州茅台" in names
        assert "比亚迪" in names
    
    def test_stock_market(self):
        """测试市场判断"""
        stock = Stock(name="测试", code="600519", market="SH")
        assert stock.market == "SH"
        stock2 = Stock(name="测试2", code="000001", market="SZ")
        assert stock2.market == "SZ"
    
    def test_extract_empty(self):
        """测试无股票文本"""
        stocks = extract_stocks("今天天气不错", search_pinyin=False)
        assert len(stocks) == 0
    
    def test_deduplication(self):
        """测试去重：同一股票被代码和名称同时提取时去重"""
        stocks = extract_stocks("贵州茅台600519涨停了", search_pinyin=False)
        codes = [s.code for s in stocks]
        assert codes.count("600519") == 1
    
    def test_pinyin_search_chinese_name(self):
        """测试拼音搜索中文股票名（全拼匹配）"""
        # 阳光电源 -> 全量 Catalog 直接按规范名匹配（pypinyin 已内置于 Catalog）
        stocks = extract_stocks("阳光电源", search_pinyin=True)
        names = [s.name for s in stocks]
        assert "阳光电源" in names
    
    def test_mention_count(self):
        """测试提及次数"""
        stocks = extract_stocks("600519涨停600519又涨停", search_pinyin=False)
        if stocks:
            assert stocks[0].mention_count == 2


# ============================================================
# 全量目录下的兼容 API 行为
# ============================================================
class TestFullCatalogExtractor:
    """旧 API 在全量 A 股目录下的行为。"""

    def test_full_catalog_coverage(self):
        """不再是 115 只手工字典，而是全量目录（>=5500）。"""
        stock_dict = get_stock_dict()
        assert len(stock_dict) >= 5500
        assert len(ALL_STOCKS) >= 5500
        assert "贵州茅台" in ALL_STOCKS
        assert ALL_STOCKS["贵州茅台"]["code"] == "600519"

    def test_pinyin_dict_still_exported(self):
        assert PINYIN_DICT["ZSYH"] == "招商银行"
        assert PINYIN_DICT["NDSD"] == "宁德时代"
        assert PINYIN_DICT["GZMT"] == "贵州茅台"
        assert get_stock_by_alias("ZSYH") == Stock("招商银行", "600036", "SH")

    def test_get_stock_by_alias(self):
        assert get_stock_by_alias("茅台") == Stock("贵州茅台", "600519", "SH")
        assert get_stock_by_alias("600519") == Stock("贵州茅台", "600519", "SH")
        assert get_stock_by_alias("招行") == Stock("招商银行", "600036", "SH")
        assert get_stock_by_alias("腾讯") == Stock("腾讯控股", "00700", "HK")
        assert get_stock_by_alias("这个 alias 不存在") is None

    def test_extract_stock_codes_helper(self):
        stocks = extract_stock_codes("今天600519涨停，002594也不错")
        assert {s.code for s in stocks} == {"600519", "002594"}
        mapping = {s.code: s for s in stocks}
        assert mapping["600519"].name == "贵州茅台"
        assert mapping["002594"].market == "SZ"

    def test_extract_stock_names_helper(self):
        stocks = extract_stock_names("贵州茅台涨停，比亚迪也不错")
        mapping = {s.code: s for s in stocks}
        assert mapping["600519"].name == "贵州茅台"
        assert mapping["002594"].name == "比亚迪"
        assert all(s.mention_count >= 1 for s in stocks)
        # 纯代码不应出现在“名称”结果里
        assert extract_stock_names("600519涨停") == []

    def test_name_and_code_mention_count_accumulates(self):
        stocks = extract_stocks("贵州茅台600519涨停了")
        assert len(stocks) == 1
        assert stocks[0].code == "600519"
        assert stocks[0].mention_count == 2

    def test_pinyin_abbreviation(self):
        stocks = extract_stocks("ZSYH和NDSD都涨了")
        assert {s.code for s in stocks} == {"600036", "300750"}

    def test_st_and_beijing_exchange(self):
        stocks = extract_stocks("*ST海王涨停，920000安徽凤凰也涨")
        mapping = {s.code: s for s in stocks}
        assert mapping["000078"].name == "ST海王"
        assert mapping["920000"].market == "BJ"

    def test_none_and_empty_text(self):
        assert extract_stocks("") == []
        assert extract_stocks(None) == []
        assert extract_stock_codes("") == []
        assert extract_stock_names("") == []
        assert analyze_stock_mentions([]) == []

    def test_clean_text(self):
        cleaned = clean_text("<b>贵州茅台</b> 涨停！")
        assert "贵州茅台" in cleaned
        assert "<b>" not in cleaned


class TestAnalyzeStockMentions:
    """批量分析：累计、去重、排序。"""

    def test_sorted_by_mention_count(self):
        posts = [
            "茅台涨了",
            "茅台又涨",
            "宁德时代涨",
            "600519涨停",
            "比亚迪和002594",
        ]
        stocks = analyze_stock_mentions(posts)
        assert [(s.name, s.mention_count) for s in stocks] == [
            ("贵州茅台", 3),
            ("比亚迪", 2),
            ("宁德时代", 1),
        ]

    def test_dedup_by_code_across_posts(self):
        posts = ["600519涨停", "贵州茅台600519又涨停"]
        stocks = analyze_stock_mentions(posts)
        codes = [s.code for s in stocks]
        assert codes == ["600519"]
        assert stocks[0].mention_count == 3

    def test_mixed_code_and_name_order(self):
        posts = [
            "600519涨停",
            "贵州茅台又涨",
            "比亚迪002594",
            "今天天气不错",
        ]
        stocks = analyze_stock_mentions(posts)
        counts = {s.code: s.mention_count for s in stocks}
        assert counts == {"600519": 2, "002594": 2}
        assert len(stocks) == 2
        # 降序且稳定
        assert [s.mention_count for s in stocks] == sorted(
            [s.mention_count for s in stocks], reverse=True
        )
        assert {s.name for s in stocks} == {"贵州茅台", "比亚迪"}
