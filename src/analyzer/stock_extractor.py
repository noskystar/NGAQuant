"""股票提取器 —— 旧 API 兼容层。

历史上本模块维护着一份 115 只股票的手工字典，每次调用都要遍历整份字典并对
每个别名跑正则。现在真正的匹配逻辑全部下沉到 :mod:`src.analyzer.stock_catalog`
（全量 5583 只 A 股 + 字典树 + 拼音/别名消歧），本模块只负责：

* 保留 ``Stock`` / ``extract_stock_codes`` / ``extract_stock_names`` /
  ``extract_stocks`` / ``analyze_stock_mentions`` / ``get_stock_dict`` /
  ``get_stock_by_alias`` 等公开 API，避免 Web、CLI、旧测试失效；
* 保留 ``PINYIN_DICT`` 与 ``ALL_STOCKS`` 两个模块级常量（``ALL_STOCKS`` 改为
  首次访问时从 Catalog 懒加载，避免 import 阶段就构建全量目录）；
* 额外保留指数与少量港美股旧条目，仅用于 ``get_stock_dict`` /
  ``get_stock_by_alias`` 的向后兼容，不参与文本匹配（目录已覆盖常用标的）。

设计约定见 ``docs/ARCHITECTURE_V2.md`` 3.3 节。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional

from .stock_catalog import (
    MANUAL_PINYIN,
    StockCatalog,
    StockInfo,
    StockMatch,
)

__all__ = [
    "Stock",
    "ALL_STOCKS",
    "PINYIN_DICT",
    "A_SHARES",
    "HK_SHARES",
    "US_STOCKS",
    "INDEXES",
    "clean_text",
    "extract_stock_codes",
    "extract_stock_names",
    "extract_stocks",
    "analyze_stock_mentions",
    "get_stock_dict",
    "get_stock_by_alias",
    "search_unknown_pinyin",
    "get_catalog",
]


@dataclass
class Stock:
    """股票信息（旧接口；相等性与哈希都只按代码判定）。"""

    name: str
    code: str
    market: str  # SH/SZ/BJ/HK/US/INDEX
    mention_count: int = 1

    def __hash__(self) -> int:
        return hash(self.code)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Stock):
            return self.code == other.code
        return False


# ==========================================
# 目录单例
# ==========================================
_CATALOG: Optional[StockCatalog] = None


def get_catalog() -> StockCatalog:
    """返回全量股票目录单例（首次调用时构建并缓存）。"""
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = StockCatalog.load()
    return _CATALOG


def _to_stock(match: StockMatch) -> Stock:
    return Stock(
        name=match.name,
        code=match.code,
        market=match.market,
        mention_count=match.count,
    )


def clean_text(text: str) -> str:
    """清理文本：去 HTML 标签与特殊符号，保留中文/英文/数字/空格。"""
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9\.\s]", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


# ==========================================
# 提取 API
# ==========================================
def extract_stock_codes(text: str) -> List[Stock]:
    """从文本中提取 6 位股票代码（带交易所前缀白名单与数字边界）。

    结果按代码聚合，``mention_count`` 为该代码在文本中的出现次数。
    """
    if not text:
        return []
    return [_to_stock(m) for m in get_catalog().match_codes(text)]


def extract_stock_names(text: str) -> List[Stock]:
    """从文本中提取股票名称 / 别名 / 拼音缩写（不含纯代码命中）。

    ``mention_count`` 只统计名称类别名的出现次数；同一只股票的代码命中不计入
    （需要总次数请用 :func:`extract_stocks`）。
    """
    if not text:
        return []
    catalog = get_catalog()
    matches = catalog.match(text)
    code_counts = {m.code: m.count for m in catalog.match_codes(text)}
    stocks: List[Stock] = []
    for match in matches:
        name_hits = match.count - code_counts.get(match.code, 0)
        if name_hits <= 0:
            continue
        stocks.append(Stock(
            name=match.name,
            code=match.code,
            market=match.market,
            mention_count=name_hits,
        ))
    return stocks


def extract_stocks(text: str, search_pinyin: bool = False) -> List[Stock]:
    """从文本中提取所有股票（名称 + 代码 + 拼音缩写），按代码去重。

    Args:
        text: 原始文本（可含 HTML、全角字符）。
        search_pinyin: 兼容旧参数；Catalog 已内置拼音匹配，此参数被忽略。

    结果按代码聚合，``mention_count`` 为该股票所有别名在文本中的出现总次数。
    """
    if not text:
        return []
    seen: Dict[str, Stock] = {}
    for match in get_catalog().match(text):
        existing = seen.get(match.code)
        if existing is None:
            seen[match.code] = _to_stock(match)
        else:
            existing.mention_count += match.count
    return list(seen.values())


def analyze_stock_mentions(posts: List[str]) -> List[Stock]:
    """统计多条帖子的股票提及，按累计 ``mention_count`` 降序返回。

    同一只股票在多篇帖子里会被累加；返回顺序稳定（次数相同按代码升序），
    便于 Web 端展示热门个股。
    """
    aggregated: Dict[str, Stock] = {}
    for post in posts or []:
        for stock in extract_stocks(post):
            existing = aggregated.get(stock.code)
            if existing is None:
                aggregated[stock.code] = stock
            else:
                existing.mention_count += stock.mention_count
    return sorted(
        aggregated.values(),
        key=lambda item: (-item.mention_count, item.code),
    )


# ==========================================
# 旧字典常量（兼容 import）
# ==========================================
_STOCK_DICT: Optional[Dict[str, Dict]] = None


def _stock_dict_from_catalog() -> Dict[str, Dict]:
    """把 Catalog 转成旧格式 ``{name: {"code", "market", "aliases"}}``（带缓存）。"""
    global _STOCK_DICT
    if _STOCK_DICT is not None:
        return _STOCK_DICT
    catalog = get_catalog()
    data: Dict[str, Dict] = {}
    for info in catalog:
        data[info.name] = {
            "code": info.code,
            "market": info.market,
            "aliases": list(info.aliases),
        }
    for name, info in _LEGACY_STOCKS.items():
        data.setdefault(name, dict(info))
    _STOCK_DICT = data
    return data


def get_stock_dict() -> Dict[str, Dict]:
    """获取完整股票字典（全量 A 股 + 少量港美股/指数兼容条目）。

    返回浅拷贝，调用方修改不会污染内部缓存。
    """
    return dict(_stock_dict_from_catalog())


# ==========================================
# 指数 / 旧版港美股（仅兼容查询，不参与文本匹配）
# ==========================================
INDEXES: Dict[str, Dict] = {
    "上证指数": {"code": "000001", "market": "INDEX",
                 "aliases": ["上证", "上证指数", "000001", "沪指", "大盘"]},
    "深证成指": {"code": "399001", "market": "INDEX",
                 "aliases": ["深证", "深证成指", "399001", "深成指"]},
    "创业板指": {"code": "399006", "market": "INDEX",
                 "aliases": ["创业板", "创业板指", "399006"]},
    "科创50": {"code": "000688", "market": "INDEX",
               "aliases": ["科创", "科创50", "000688"]},
    "沪深300": {"code": "000300", "market": "INDEX",
                "aliases": ["沪深300", "000300", "hs300"]},
    "上证50": {"code": "000016", "market": "INDEX", "aliases": ["上证50", "000016"]},
    "中证500": {"code": "000905", "market": "INDEX", "aliases": ["中证500", "000905"]},
    "中证1000": {"code": "000852", "market": "INDEX", "aliases": ["中证1000", "000852"]},
    "恒生指数": {"code": "HSI", "market": "INDEX",
                 "aliases": ["恒指", "恒生", "HSI", "HangSeng"]},
    "纳斯达克": {"code": "IXIC", "market": "INDEX",
                 "aliases": ["纳指", "纳斯达克", "IXIC", "Nasdaq"]},
    "标普500": {"code": "SPX", "market": "INDEX",
                "aliases": ["标普", "标普500", "SPX", "S&P500"]},
    "道琼斯": {"code": "DJI", "market": "INDEX",
               "aliases": ["道指", "道琼斯", "DJI", "DowJones"]},
}

HK_SHARES: Dict[str, Dict] = {
    "京东": {"code": "09618", "market": "HK", "aliases": ["京东", "09618", "JD"]},
    "网易": {"code": "09999", "market": "HK", "aliases": ["网易", "09999", "NetEase"]},
    "百度": {"code": "09888", "market": "HK", "aliases": ["百度", "09888", "Baidu"]},
    "快手": {"code": "01024", "market": "HK", "aliases": ["快手", "01024", "Kuaishou"]},
    "港交所": {"code": "00388", "market": "HK", "aliases": ["港交所", "00388", "HKEX"]},
    "中芯国际H": {"code": "00981", "market": "HK", "aliases": ["中芯H", "00981"]},
    "药明生物": {"code": "02269", "market": "HK", "aliases": ["药明生物", "02269"]},
    "比亚迪股份": {"code": "01211", "market": "HK", "aliases": ["比亚迪H", "01211"]},
}

US_STOCKS: Dict[str, Dict] = {
    "微软": {"code": "MSFT", "market": "US", "aliases": ["微软", "MSFT", "Microsoft"]},
    "谷歌": {"code": "GOOGL", "market": "US", "aliases": ["谷歌", "GOOGL", "Google"]},
    "亚马逊": {"code": "AMZN", "market": "US", "aliases": ["亚马逊", "AMZN", "Amazon"]},
    "Meta": {"code": "META", "market": "US", "aliases": ["Meta", "Facebook", "脸书"]},
    "台积电": {"code": "TSM", "market": "US", "aliases": ["台积电", "TSM", "TSMC"]},
    "AMD": {"code": "AMD", "market": "US", "aliases": ["AMD", "超威"]},
    "英特尔": {"code": "INTC", "market": "US", "aliases": ["英特尔", "INTC", "Intel"]},
    "奈飞": {"code": "NFLX", "market": "US", "aliases": ["奈飞", "NFLX", "Netflix"]},
    "博通": {"code": "AVGO", "market": "US", "aliases": ["博通", "AVGO", "Broadcom"]},
    "理想汽车": {"code": "LI", "market": "US", "aliases": ["理想", "理想汽车", "LI"]},
    "蔚来": {"code": "NIO", "market": "US", "aliases": ["蔚来", "NIO"]},
    "小鹏汽车": {"code": "XPEV", "market": "US", "aliases": ["小鹏", "小鹏汽车", "XPEV"]},
}

_LEGACY_STOCKS: Dict[str, Dict] = {**INDEXES, **HK_SHARES, **US_STOCKS}


# ==========================================
# PINYIN_DICT：人工缩写表 + 旧指数/HK/US 条目
# ==========================================
_LEGACY_PINYIN: Dict[str, str] = {
    # 指数（旧字典）
    "SZZS": "上证指数", "SZ": "上证指数", "沪指": "上证指数",
    "SZCZ": "深证成指", "深成指": "深证成指",
    "CYBZ": "创业板指", "CYB": "创业板指",
    "KC50": "科创50", "KC": "科创50",
    "HS300": "沪深300",
    "HSZS": "恒生指数", "恒指": "恒生指数",
    "NSDK": "纳斯达克", "纳指": "纳斯达克",
    "SPX": "标普500",
    "DJI": "道琼斯",
    # 旧版港美股
    "JD": "京东", "WY": "网易", "BD": "百度", "KS": "快手",
    "HKEX": "港交所", "MSFT": "微软", "GOOGL": "谷歌", "AMZN": "亚马逊",
    "META": "Meta", "TSM": "台积电", "AMD": "AMD", "INTC": "英特尔",
    "NFLX": "奈飞", "AVGO": "博通", "LI": "理想汽车", "NIO": "蔚来",
    "XPEV": "小鹏汽车",
}

PINYIN_DICT: Dict[str, str] = {**MANUAL_PINYIN, **_LEGACY_PINYIN}

def __getattr__(name: str):
    """模块级懒加载：``ALL_STOCKS`` / ``A_SHARES`` 首次访问时才构建全量目录。"""
    if name == "ALL_STOCKS":
        data = _stock_dict_from_catalog()
        globals()["ALL_STOCKS"] = data
        return data
    if name == "A_SHARES":
        data = {
            n: d for n, d in _stock_dict_from_catalog().items()
            if d.get("market") in ("SH", "SZ", "BJ")
        }
        globals()["A_SHARES"] = data
        return data
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# ==========================================
# 旧查询 API
# ==========================================
def get_stock_by_alias(alias: str) -> Optional[Stock]:
    """通过代码 / 名称 / 别名 / 拼音缩写查找股票，找不到返回 ``None``。"""
    if not alias:
        return None
    alias = alias.strip()
    catalog = get_catalog()

    info: Optional[StockInfo] = catalog.lookup_alias(alias)
    if info is not None:
        return Stock(name=info.name, code=info.code, market=info.market)

    # 旧版 2 字母缩写 / 指数 / 港美股兜底
    legacy_name = PINYIN_DICT.get(alias.upper())
    if legacy_name:
        found = _stock_dict_from_catalog().get(legacy_name)
        if found:
            return Stock(name=legacy_name, code=found["code"], market=found["market"])

    # 只扫旧版兼容表（指数/港美股），Catalog 条目上面已经查过，避免全量遍历
    upper = alias.upper()
    for name, info_dict in _LEGACY_STOCKS.items():
        if info_dict.get("code") == alias:
            return Stock(name=name, code=info_dict["code"], market=info_dict["market"])
        if upper in [str(a).upper() for a in info_dict.get("aliases", [])]:
            return Stock(name=name, code=info_dict["code"], market=info_dict["market"])
    return None


def search_unknown_pinyin(text: str, already_found: set) -> List[Stock]:
    """兼容旧接口：从文本中按拼音缩写补齐股票。

    Catalog 已内置拼音匹配，这里只对 ``already_found`` 之外的结果去重后返回。
    """
    if not text:
        return []
    seen = {str(item) for item in (already_found or set())}
    results: List[Stock] = []
    for stock in extract_stocks(text):
        if stock.name in seen or stock.code in seen:
            continue
        seen.add(stock.name)
        results.append(stock)
    return results


# 测试入口：``./venv/bin/python -m src.analyzer.stock_extractor``
if __name__ == "__main__":
    _test_cases = [
        "今天茅台又跌了，我觉得600519可以抄底了。比亚迪最近不错，002594可以关注。",
        "宁德时代300750也有机会，新能源看好隆基601012和阳光电源",
        "纳指科技股大涨，AAPL和NVDA创新高，特斯拉TSLA回调",
        "腾讯00700和阿里09988港股反弹，小米01810也不错",
        "上证指数和创业板指都涨了，沪深300 hs300看好",
    ]
    for _i, _text in enumerate(_test_cases, 1):
        print(f"\n测试 {_i}: {_text[:50]}...")
        _stocks = extract_stocks(_text)
        print(f"提取到 {len(_stocks)} 只股票:")
        for _stock in _stocks:
            print(f"  - {_stock.name} ({_stock.code}.{_stock.market}) x{_stock.mention_count}")
