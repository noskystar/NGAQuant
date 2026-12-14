"""全量 A 股股票目录 + 字典树匹配 + 拼音/别名消歧。

设计目标
--------
旧实现 ``stock_extractor.py`` 依赖 115 只手工字典，每篇帖子都要遍历整份字典、
逐个别名跑正则，既慢又覆盖不全。本模块用 ``data/a_stock_list.csv``（5583 只）
构建一份**只读目录**，并在此基础上提供三层匹配：

1. **字符字典树（Trie）**：收录长度 >= 3 的规范中文名及去后缀/去 ST 前缀后的
   唯一别名。扫描时每个位置取最长匹配，因此 ``中国建筑`` 不会被 ``中国`` 抢走，
   ``美的集团`` 优先于 ``美的``。单条 500 字文本远低于 10ms。
2. **6 位代码**：带交易所前缀白名单，前后不能紧邻数字，避免从长数字串里截出代码。
3. **拼音缩写 / 英文缩写**：``pypinyin`` 生成首字母缩写 + 人工映射表（人工优先）。
   自动生成的缩写一旦映射到多只股票就直接丢弃（歧义即弃），因此 ``THE``、``ALL``
   这类高频英文词不会变成股票。

所有匹配结果按代码聚合：``StockMatch.count`` 是该股票所有别名在文本中的出现
总次数，``matched`` 记录命中的别名。A 股目录里 2 字规范名只有 ``柳工``，
默认不进入字典树，只能通过人工别名表命中，用于压制 ``天气`` / ``不错`` 一类误报。

本模块完全离线，不依赖 akshare，也不访问网络。
"""
from __future__ import annotations

import csv
import json
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, Iterable, Iterator, Optional

try:  # pypinyin 是项目已有依赖；缺失时降级为「无拼音」，不抛异常
    from pypinyin import Style as _PinyinStyle
    from pypinyin import lazy_pinyin as _lazy_pinyin
except Exception:  # pragma: no cover - 依赖缺失时的降级路径
    _lazy_pinyin = None  # type: ignore[assignment]
    _PinyinStyle = None  # type: ignore[assignment]


# ============================================================
# 路径与常量
# ============================================================
# src/analyzer/stock_catalog.py -> parents[2] == 项目根目录
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CSV_PATH = _PROJECT_ROOT / "data" / "a_stock_list.csv"

# 6 位 A 股代码前缀白名单（含北交所 920 / 83x / 87x）
_CODE_PATTERN = re.compile(
    r"(?<!\d)"
    r"((?:600|601|603|605|688|689|000|001|002|003|300|301|430|83\d|87\d|920)\d{3})"
    r"(?!\d)"
)

# 常见公司后缀：去掉后若仍 >= 3 字且唯一，就作为别名（例如 东方财富 -> 无后缀命中）
_NAME_SUFFIXES: tuple[str, ...] = (
    "股份", "集团", "控股", "科技", "银行", "证券", "汽车", "电器", "医药", "生物",
    "能源", "环保", "传媒", "文化", "电子", "材料", "新材", "智能", "重工", "机械",
    "发展", "国际", "实业",
)

# 过于通用的词不能作为「自动派生」别名，否则 "AI 的发展速度" 会命中 ST发展。
# 人工别名表（茅台/招行/宁王…）不受此限制。
_GENERIC_ALIASES: frozenset[str] = frozenset({
    "发展", "国际", "实业", "科技", "集团", "控股", "股份", "银行", "证券",
    "汽车", "电器", "医药", "生物", "能源", "环保", "传媒", "文化", "电子",
    "材料", "新材", "智能", "重工", "机械", "中国", "华夏", "东方", "南方",
    "北方", "西部", "东部", "中兴", "中泰", "中金",
})

# 需要从名称里剥离的市场状态前缀（匹配时仍保留完整 ST 名）
_NAME_PREFIX_PATTERN = re.compile(r"^(?:\*?ST|S\*ST|SST|XD|XR|DR)")
# 除权除息等临时前缀：名称里出现时直接去掉（ST 前缀保留）
_MARKET_PREFIX_PATTERN = re.compile(r"^(?:XD|XR|DR)")

# 数据快照修复：CSV 在导出时把带 XD 前缀的 4 字名截断成 3 字
# （例如 601328 导出成 "XD交通银"，真实名称是 "交通银行"）。这里按代码
# 还原规范名；若 CSV 已刷新为完整名称则不生效。
_SNAPSHOT_NAME_REPAIRS: dict[str, str] = {
    "600742": "富维股份",
    "600827": "百联股份",
    "600901": "江苏金租",
    "601136": "首创证券",
    "601188": "龙江交通",
    "601328": "交通银行",
    "601330": "绿色动力",
    "601658": "邮储银行",
    "601988": "中国银行",
    "920026": "卓兆点胶",
}

# 全角 -> 半角字母数字
_FULLWIDTH_MAP = {
    ord("＊"): "*",
    **{0xFF21 + i: 0x41 + i for i in range(26)},
    **{0xFF41 + i: 0x61 + i for i in range(26)},
    **{0xFF10 + i: 0x30 + i for i in range(10)},
}


@dataclass(frozen=True)
class StockInfo:
    """目录中的一只股票（不可变，可安全共享）。"""

    code: str
    name: str
    market: str
    pinyin: str = ""
    aliases: tuple[str, ...] = ()


@dataclass
class StockMatch:
    """一次文本匹配聚合后的结果。"""

    code: str
    name: str
    market: str
    count: int = 1
    matched: list[str] = field(default_factory=list)


def _normalize(text: str) -> str:
    """全角转半角、去空白、规范大小写敏感键。

    英文/数字统一转成半角并保留原样（不做大小写折叠），中文原样保留，供字典树使用。
    """
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    return text.translate(_FULLWIDTH_MAP).strip()


def _normalize_name(name: str) -> str:
    """规范股票名称：去空白、去前导 ``*``、去掉 XD/XR/DR 临时前缀。

    保留 ``ST`` 前缀（``ST海王`` 仍然按 ST 名匹配，核心名另作别名）。
    """
    name = _normalize(name)
    name = re.sub(r"\s+", "", name)
    name = name.lstrip("*")
    market_prefix = _MARKET_PREFIX_PATTERN.match(name)
    if market_prefix:
        name = name[market_prefix.end():]
    return name


def _upper_ascii(text: str) -> str:
    """把 ASCII 字母折叠为大写，中文不动；用于别名/缩写索引键。"""
    return "".join(ch.upper() if ch.isascii() else ch for ch in text)


def _market_of_code(code: str) -> str:
    """按代码推断市场（用于目录里查不到的代码）。"""
    if code.startswith(("600", "601", "603", "605", "688", "689")):
        return "SH"
    if code.startswith(("430", "83", "87", "920", "8", "4")):
        return "BJ"
    return "SZ"


def _repair_snapshot_name(code: str, name: str) -> str:
    """还原被 XD 前缀截断的规范名（仅当快照名以临时前缀开头且能前缀匹配）。"""
    fixed = _SNAPSHOT_NAME_REPAIRS.get(code)
    if not fixed:
        return name
    prefix_match = _MARKET_PREFIX_PATTERN.match(name)
    if not prefix_match:
        return name
    core = name[prefix_match.end():]
    return fixed if fixed.startswith(core) else name


def _full_pinyin(name: str) -> str:
    """生成全拼（小写、无分隔），例如 ``贵州茅台 -> guizhoumaotai``。"""
    if not _lazy_pinyin:
        return ""
    try:
        parts = _lazy_pinyin(name)
    except Exception:  # pragma: no cover - 生僻字异常降级
        return ""
    return "".join(p.lower() for p in parts if p)


def _initials(name: str) -> str:
    """生成首字母缩写（大写）。ASCII 片段整体保留（``TCL科技 -> TCLKJ``）。

    必须用 ``Style.FIRST_LETTER``：默认风格会把汉字转成完整拼音，而完整拼音
    同样是 ASCII 字符串，仅凭 ``isascii()`` 无法区分「原始英文片段」和「汉字
    的罗马化结果」，会得到 ``贵州茅台 -> GUIZHOOMAOTAI`` 这种错误缩写。
    """
    if not _lazy_pinyin or not _PinyinStyle:
        return ""
    try:
        parts = _lazy_pinyin(name, style=_PinyinStyle.FIRST_LETTER)
    except Exception:  # pragma: no cover
        return ""
    return "".join(
        ch.upper()
        for part in parts if part
        for ch in part
        if ch.isascii() and ch.isalnum()
    )


# ============================================================
# 人工别名表：别名 -> 股票名称或 6 位代码
# ============================================================
# 只收录「口语/黑话里几乎唯一指向」的简称，构建时还会再做一次唯一性校验，
# 任何冲突或指向不存在标的的条目都会被静默丢弃（不会影响其他别名）。
MANUAL_ALIASES: dict[str, str] = {
    # --- 白酒 / 食品饮料 ---
    "茅台": "贵州茅台",
    "五粮液": "五粮液",
    "老窖": "泸州老窖",
    "洋河": "洋河股份",
    "汾酒": "山西汾酒",
    "古井贡": "古井贡酒",
    "酒鬼": "酒鬼酒",
    "水井坊": "水井坊",
    "迎驾": "迎驾贡酒",
    "口子窖": "口子窖",
    "老白干": "老白干酒",
    "顺鑫": "顺鑫农业",
    "伊利": "伊利股份",
    "光明乳业": "光明乳业",
    "海天": "海天味业",
    "中炬": "中炬高新",
    "千禾": "千禾味业",
    "恒顺": "恒顺醋业",
    "双汇": "双汇发展",
    "牧原": "牧原股份",
    "温氏": "温氏股份",
    "新希望": "新希望",
    "海大": "海大集团",
    "大北农": "大北农",
    "隆平": "隆平高科",
    "登海": "登海种业",
    "荃银": "荃银高科",
    "苏垦": "苏垦农发",
    "北大荒": "北大荒",
    "中免": "中国中免",
    "王府井": "王府井",
    "永辉": "永辉超市",
    "苏宁": "ST易购",
    "美凯龙": "美凯龙",
    "安井": "安井食品",
    "绝味": "绝味食品",
    "洽洽": "洽洽食品",
    "桃李": "桃李面包",
    "东鹏": "东鹏饮料",
    "青岛啤酒": "青岛啤酒",
    "重庆啤酒": "重庆啤酒",
    "燕京": "燕京啤酒",
    # --- 家电 / 消费电子 ---
    "格力": "格力电器",
    "美的": "美的集团",
    "海尔": "海尔智家",
    "海信": "海信视像",
    "苏泊尔": "苏泊尔",
    "九阳": "九阳股份",
    "小熊": "小熊电器",
    "科沃斯": "科沃斯",
    "安克": "安克创新",
    "漫步者": "漫步者",
    "欧派": "欧派家居",
    "顾家": "顾家家居",
    # --- 新能源 / 锂电 / 光伏 ---
    "宁王": "宁德时代",
    "宁德": "宁德时代",
    "迪子": "比亚迪",
    "隆基": "隆基绿能",
    "通威": "通威股份",
    "晶澳": "晶澳科技",
    "天合": "天合光能",
    "晶科": "晶科能源",
    "亿纬": "亿纬锂能",
    "天赐": "天赐材料",
    "恩捷": "恩捷股份",
    "赣锋": "赣锋锂业",
    "天齐": "天齐锂业",
    "盐湖": "盐湖股份",
    "华友": "华友钴业",
    "中伟": "中伟新材",
    "璞泰来": "璞泰来",
    "杉杉": "杉杉股份",
    "当升": "当升科技",
    "容百": "容百科技",
    "先导": "先导智能",
    "杭可": "杭可科技",
    "科达利": "科达利",
    "金风": "金风科技",
    "明阳": "明阳智能",
    "运达": "运达股份",
    "大金": "大金重工",
    "东方电缆": "东方电缆",
    "德业": "德业股份",
    "锦浪": "锦浪科技",
    "固德威": "固德威",
    "禾迈": "禾迈股份",
    "昱能": "昱能科技",
    "派能": "派能科技",
    "鹏辉": "鹏辉能源",
    "南都": "南都电源",
    "许继": "许继电气",
    "平高": "平高电气",
    "思源": "思源电气",
    "特变": "特变电工",
    "正泰": "正泰电器",
    "良信": "良信股份",
    "宏发": "宏发股份",
    "汇川": "汇川技术",
    "麦格米特": "麦格米特",
    "欣旺达": "欣旺达",
    "国轩": "国轩高科",
    "孚能": "孚能科技",
    "阳光电源": "阳光电源",
    # --- 半导体 / 科技 / AI / 算力 ---
    "中芯": "中芯国际",
    "海光": "海光信息",
    "韦尔": "豪威集团",
    "兆易": "兆易创新",
    "紫光": "紫光国微",
    "讯飞": "科大讯飞",
    "海康": "海康威视",
    "大华": "大华股份",
    "立讯": "立讯精密",
    "京东方": "京东方A",
    "歌尔": "歌尔股份",
    "蓝思": "蓝思科技",
    "联创": "联创电子",
    "水晶": "水晶光电",
    "三安": "三安光电",
    "闻泰": "闻泰科技",
    "卓胜微": "卓胜微",
    "圣邦": "圣邦股份",
    "汇顶": "汇顶科技",
    "澜起": "澜起科技",
    "中微": "中微公司",
    "拓荆": "拓荆科技",
    "华海清科": "华海清科",
    "盛美": "盛美上海",
    "芯源微": "芯源微",
    "长川": "长川科技",
    "精测": "精测电子",
    "中环": "TCL中环",
    "浪潮": "浪潮信息",
    "寒武纪": "寒武纪",
    "云从": "云从科技",
    "昆仑万维": "昆仑万维",
    "万兴": "万兴科技",
    "掌阅": "掌阅科技",
    "中文在线": "中文在线",
    "视觉中国": "视觉中国",
    "三六零": "三六零",
    "中际旭创": "中际旭创",
    "新易盛": "新易盛",
    "天孚": "天孚通信",
    "光迅": "光迅科技",
    "剑桥": "剑桥科技",
    "华工": "华工科技",
    "太辰光": "太辰光",
    "源杰": "源杰科技",
    "长飞": "长飞光纤",
    "亨通": "亨通光电",
    "中兴": "中兴通讯",
    "烽火": "烽火通信",
    "紫光股份": "紫光股份",
    "用友": "用友网络",
    "深信服": "深信服",
    "启明星辰": "启明星辰",
    "奇安信": "奇安信",
    "卫宁": "卫宁健康",
    "创业慧康": "创业慧康",
    "恒生电子": "恒生电子",
    "同花顺": "同花顺",
    "指南针": "指南针",
    "财富趋势": "财富趋势",
    # --- 银行 / 券商 / 保险 ---
    "招行": "招商银行",
    "工行": "工商银行",
    "建行": "建设银行",
    "农行": "农业银行",
    "中行": "中国银行",
    "交行": "交通银行",
    "邮储": "邮储银行",
    "浦发": "浦发银行",
    "兴业": "兴业银行",
    "民生": "民生银行",
    "光大": "光大银行",
    "华夏": "华夏银行",
    "北京银行": "北京银行",
    "上海银行": "上海银行",
    "江苏银行": "江苏银行",
    "杭州银行": "杭州银行",
    "成都银行": "成都银行",
    "东财": "东方财富",
    "华泰": "华泰证券",
    "国君": "国泰海通",
    "海通": "国泰海通",
    "广发": "广发证券",
    "中信建投": "中信建投",
    "中金": "中金公司",
    "申万": "申万宏源",
    "东方证券": "东方证券",
    "财通": "财通证券",
    "平安": "中国平安",
    "人寿": "中国人寿",
    "太保": "中国太保",
    "人保": "中国人保",
    # --- 医药 ---
    "恒瑞": "恒瑞医药",
    "迈瑞": "迈瑞医疗",
    "药明": "药明康德",
    "爱尔": "爱尔眼科",
    "片仔癀": "片仔癀",
    "智飞": "智飞生物",
    "沃森": "沃森生物",
    "康泰": "康泰生物",
    "长春高新": "长春高新",
    "复星": "复星医药",
    "云南白药": "云南白药",
    "同仁堂": "同仁堂",
    "华润三九": "华润三九",
    "东阿阿胶": "东阿阿胶",
    "白云山": "白云山",
    "以岭": "以岭药业",
    "康希诺": "康希诺",
    "万泰": "万泰生物",
    "康龙": "康龙化成",
    "泰格": "泰格医药",
    "凯莱英": "凯莱英",
    "博腾": "博腾股份",
    "通策": "通策医疗",
    "美年": "美年健康",
    "国际医学": "国际医学",
    # --- 能源 / 电力 / 煤炭 / 有色 ---
    "长电": "长江电力",
    "神华": "中国神华",
    "陕煤": "陕西煤业",
    "中煤": "中煤能源",
    "兖矿": "兖矿能源",
    "潞安": "潞安环能",
    "山煤": "山煤国际",
    "平煤": "平煤股份",
    "核电": "中国核电",
    "国电": "国电电力",
    "大唐": "大唐发电",
    "华电": "华电国际",
    "中石油": "中国石油",
    "中海油": "中国海油",
    "海油": "中国海油",
    "中石化": "中国石化",
    "广汇": "广汇能源",
    "川投": "川投能源",
    "万华": "万华化学",
    "华鲁": "华鲁恒升",
    "扬农": "扬农化工",
    "龙佰": "龙佰集团",
    "合盛": "合盛硅业",
    "兴发": "兴发集团",
    "云天化": "云天化",
    "湖北宜化": "湖北宜化",
    "藏格": "藏格矿业",
    "紫金": "紫金矿业",
    "洛阳钼业": "洛阳钼业",
    "江西铜业": "江西铜业",
    "云铝": "云铝股份",
    "神火": "神火股份",
    "南山铝业": "南山铝业",
    "包钢": "包钢股份",
    "宝钢": "宝钢股份",
    "鞍钢": "鞍钢股份",
    "华菱": "华菱钢铁",
    "南钢": "南钢股份",
    "太钢": "太钢不锈",
    "首钢": "首钢股份",
    "河钢": "河钢股份",
    # --- 军工 ---
    "沈飞": "中航沈飞",
    "西飞": "中航西飞",
    "成飞": "中航成飞",
    "航发": "航发动力",
    "中航光电": "中航光电",
    "中航重机": "中航重机",
    "洪都": "洪都航空",
    "长城军工": "长城军工",
    "内蒙一机": "内蒙一机",
    "北方导航": "北方导航",
    "中国船舶": "中国船舶",
    "中船防务": "中船防务",
    "中国卫通": "中国卫通",
    "航天电子": "航天电子",
    "航天电器": "航天电器",
    # --- 机器人 / 汽车 / 低空 ---
    "埃斯顿": "埃斯顿",
    "拓斯达": "拓斯达",
    "机器人": "机器人",
    "新时达": "新时达",
    "双环": "双环传动",
    "中大力德": "中大力德",
    "步科": "步科股份",
    "鸣志": "鸣志电器",
    "三花": "三花智控",
    "拓普": "拓普集团",
    "均胜": "均胜电子",
    "万丰": "万丰奥威",
    "宗申": "宗申动力",
    "中信海直": "中信海直",
    "纵横": "纵横股份",
    "长城汽车": "长城汽车",
    "长安": "长安汽车",
    "上汽": "上汽集团",
    "广汽": "广汽集团",
    "北汽": "北汽蓝谷",
    "江淮": "江淮汽车",
    "赛皇": "赛力斯",
    "小康": "赛力斯",
    "福耀": "福耀玻璃",
    "潍柴": "潍柴动力",
    "宇通": "宇通客车",
    "重汽": "中国重汽",
    # --- 中字头 / 基建 / 地产 / 交运 ---
    "移动": "中国移动",
    "电信": "中国电信",
    "联通": "中国联通",
    "中建": "中国建筑",
    "中铁": "中国中铁",
    "铁建": "中国铁建",
    "交建": "中国交建",
    "中冶": "中国中冶",
    "中车": "中国中车",
    "电建": "中国电建",
    "能建": "中国能建",
    "海控": "中远海控",
    "中铝": "中国铝业",
    "万科": "万科A",
    "保利": "保利发展",
    "金地": "金地集团",
    "招商蛇口": "招商蛇口",
    "华发": "华发股份",
    "滨江": "滨江集团",
    "新城": "新城控股",
    "海螺": "海螺水泥",
    "冀东": "金隅冀东",
    "华新": "华新建材",
    "上港": "上港集团",
    "宁波港": "宁波港",
    "青岛港": "青岛港",
    "顺丰": "顺丰控股",
    "圆通": "圆通速递",
    "韵达": "韵达股份",
    "申通": "申通快递",
    "上海机场": "上海机场",
    "白云机场": "白云机场",
    "京沪高铁": "京沪高铁",
    "大秦铁路": "大秦铁路",
    "中国广核": "中国广核",
    # --- 港股 / 美股常用简称（少量，market=HK/US） ---
    "腾讯": "腾讯控股",
    "阿里": "阿里巴巴",
    "美团": "美团",
    "小米": "小米集团",
    "英伟达": "英伟达",
    "特斯拉": "特斯拉",
    "苹果": "苹果",
}

# ============================================================
# 拼音缩写人工表（旧文件 PINYIN_DICT 兼容 + 常用扩展）
# 别名 -> 股票名称；人工表优先于 pypinyin 自动生成结果。
# 说明：只有长度 >= 3 的缩写在 Catalog 内参与匹配，避免 JD / MT 这类
# 两字母串在英文里误伤（旧字典里的短缩写仍保留在 PINYIN_DICT 供老代码 import）。
# ============================================================
MANUAL_PINYIN: dict[str, str] = {
    "GZMT": "贵州茅台", "MZMT": "贵州茅台", "MTJJ": "贵州茅台",
    "WLY": "五粮液",
    "LZLJ": "泸州老窖",
    "YHGF": "洋河股份",
    "SXFJ": "山西汾酒",
    "GJGJ": "古井贡酒",
    "BYD": "比亚迪",
    "NDSD": "宁德时代", "ND": "宁德时代",
    "LJLN": "隆基绿能",
    "TWGF": "通威股份",
    "YGDY": "阳光电源",
    "JAKJ": "晶澳科技",
    "THGN": "天合光能",
    "JKYN": "晶科能源",
    "TCCL": "天赐材料",
    "EJGF": "恩捷股份",
    "ZSYH": "招商银行",
    "PAYH": "平安银行",
    "XYZH": "兴业银行",
    "NBYH": "宁波银行",
    "GSYH": "工商银行",
    "JSYH": "建设银行",
    "NYZH": "农业银行",
    "ZXZQ": "中信证券",
    "DFCF": "东方财富",
    "HTZQ": "华泰证券",
    "GTJA": "国泰海通",
    "ZXGJ": "中芯国际",
    "HGXX": "海光信息",
    "BFHC": "北方华创",
    "WEHF": "韦尔股份",
    "ZYCX": "兆易创新",
    "ZGGW": "紫光国微",
    "KFXF": "科大讯飞",
    "JSBG": "金山办公",
    "HKSW": "海康威视",
    "LXMJ": "立讯精密",
    "JDFA": "京东方A",
    "HRYY": "恒瑞医药",
    "MRYL": "迈瑞医疗",
    "YMKD": "药明康德",
    "AEYK": "爱尔眼科",
    "ZFSW": "智飞生物",
    "MDJT": "美的集团",
    "GLDQ": "格力电器",
    "YLGF": "伊利股份",
    "ZGZM": "中国中免",
    "CCQC": "长城汽车",
    "CAQC": "长安汽车",
    "TXGK": "腾讯控股",
    "ALBB": "阿里巴巴", "AL": "阿里巴巴",
    "MT": "美团",
    "JD": "京东",
    "XMJT": "小米集团",
    "WY": "网易",
    "BD": "百度",
    # 常用扩展（只保留指向真实标的、缩写在口语中基本唯一的条目）
    "ZGLT": "中国联通",
    "ZGYD": "中国移动",
    "ZGDX": "中国电信",
    "ZGJZ": "中国建筑",
    "ZGZT": "中国中铁",
    "ZGTJ": "中国铁建",
    "ZGJJ": "中国交建",
    "ZGCY": "中国船舶",
    "ZGSH": "中国石化",
    "ZGSY": "中国石油",
    "ZGHY": "中国海油",
    "ZGSHENHUA": "中国神华",
    "CJDL": "长江电力",
    "SXMY": "陕西煤业",
    "ZGPT": "中国平安",
    "ZGRS": "中国人寿",
    "ZGTP": "中国太保",
    "ZGHD": "中国核电",
    "ZGZY": "中国中冶",
    "ZGNJ": "中国能建",
    "ZGDJ": "中国电建",
    "ZGLY": "中国铝业",
    "ZGPA": "中国平安",
    "ZSY": "招商银行",
    "XYYH": "兴业银行",
    "JTYH": "交通银行",
    "ZGYH": "中国银行",
    "MSYH": "民生银行",
    "PFYH": "浦发银行",
    "GDYH": "光大银行",
    "HXYH": "华夏银行",
    "BJYH": "北京银行",
    "SHYH": "上海银行",
    "JSYH2": "江苏银行",
    "HZYH": "杭州银行",
    "CDYH": "成都银行",
    "GFZQ": "广发证券",
    "ZXJT": "中信建投",
    "ZJGS": "中金公司",
    "SWHY": "申万宏源",
    "DFZQ": "东方证券",
    "CTZQ": "财通证券",
    "TZZQ": "天风证券",
    "GJZQ": "国金证券",
    "GFZQ2": "国海证券",
    "HTGD": "亨通光电",
    "SMIC": "中芯国际",
    "CATL": "宁德时代",
    "BOE": "京东方A",
    "TCL": "TCL科技",
    "BABA": "阿里巴巴",
    "BIDU": "百度",
    "NIO": "蔚来",
    "XPEV": "小鹏汽车",
    "NVIDIA": "英伟达",
}

# 港股/美股常用标的（不进 A 股目录，market 单独标记）
_OVERSEAS: dict[str, dict[str, object]] = {
    "腾讯控股": {"code": "00700", "market": "HK", "aliases": ["腾讯"]},
    "阿里巴巴": {"code": "09988", "market": "HK", "aliases": ["阿里"]},
    "美团": {"code": "03690", "market": "HK", "aliases": ["美团"]},
    "小米集团": {"code": "01810", "market": "HK", "aliases": ["小米"]},
    "英伟达": {"code": "NVDA", "market": "US", "aliases": ["英伟达"]},
    "特斯拉": {"code": "TSLA", "market": "US", "aliases": ["特斯拉"]},
    "苹果": {"code": "AAPL", "market": "US", "aliases": ["苹果"]},
}


class StockCatalog:
    """全量 A 股目录与匹配器。

    实例构建后内部结构只读，可被多线程共享。默认读取项目根目录
    ``data/a_stock_list.csv``，并读取同目录下的可选 ``stock_aliases.json``
    （格式 ``{"别名": "代码"}``）做人工别名补充。
    """

    _instance: ClassVar[Optional["StockCatalog"]] = None
    _instances: ClassVar[dict[str, "StockCatalog"]] = {}
    _lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(
        self,
        stocks: Iterable[StockInfo],
        *,
        manual_aliases: Optional[dict[str, str]] = None,
        manual_pinyin: Optional[dict[str, str]] = None,
        json_aliases: Optional[dict[str, str]] = None,
    ) -> None:
        self._by_code: dict[str, StockInfo] = {}
        # 代码 -> 原始条目（含尚未补全的别名），先占位再整体替换
        raw_infos: dict[str, StockInfo] = {}
        for info in stocks:
            name = _normalize_name(info.name)
            if not name or not info.code:
                continue
            if info.code in self._by_code:
                continue
            raw_infos[info.code] = StockInfo(
                code=str(info.code), name=name, market=info.market,
                pinyin=info.pinyin, aliases=tuple(info.aliases),
            )
            self._by_code[info.code] = raw_infos[info.code]

        self._name_to_code: dict[str, str] = {}
        for code, info in raw_infos.items():
            self._name_to_code.setdefault(_upper_ascii(info.name), code)

        # alias -> set(codes)，后面的唯一性校验依赖它
        alias_targets: dict[str, set[str]] = {}
        # 题目明确要求 ST 核心名（ST海王 -> 海王）也能匹配，即使只有 2 字
        short_alias_ok: set[str] = set()

        def add_alias(alias: str, code: str) -> None:
            alias = _normalize_name(alias)
            if not alias:
                return
            alias_targets.setdefault(_upper_ascii(alias), set()).add(code)

        # 1) 规范名（长度 >= 3 才进字典树；2 字名只能走人工别名）
        official_alias: dict[str, str] = {}
        for code, info in raw_infos.items():
            if len(info.name) >= 3:
                add_alias(info.name, code)
                official_alias.setdefault(_upper_ascii(info.name), code)
            for alias in info.aliases:      # 港美股等条目自带的别名
                add_alias(alias, code)

        # 2) 人工别名（允许 2 字，例如 茅台/招行/宁王）
        manual: dict[str, str] = dict(manual_aliases or {})
        json_alias_map: dict[str, str] = {}
        for alias, target in dict(json_aliases or {}).items():
            target = str(target).strip()
            if target in raw_infos:
                json_alias_map[_normalize_name(alias)] = target
        manual.update(json_alias_map)
        for alias, target in manual.items():
            code = self._resolve_target(target)
            if code:
                add_alias(alias, code)

        # 3) 去后缀别名（东方财富 -> 东方财富 本身无后缀；海康威视 无）
        for code, info in raw_infos.items():
            name = info.name
            core = name
            prefix_match = _NAME_PREFIX_PATTERN.match(core)
            if prefix_match:
                core = core[prefix_match.end():]
            for suffix in _NAME_SUFFIXES:
                if core.endswith(suffix) and len(core) - len(suffix) >= 3:
                    add_alias(core[: -len(suffix)], code)
            if core != name and len(core) >= 3:
                add_alias(core, code)          # ST 核心名，仅 >=3 字
            elif (
                core != name
                and len(core) == 2
                and len(name) >= 4
                and core not in _GENERIC_ALIASES
            ):
                # ST 核心名 2 字（ST海王 -> 海王）：支持，但通用词（ST发展 -> 发展）跳过。
                add_alias(core, code)
                short_alias_ok.add(_upper_ascii(_normalize_name(core)))
            if name.endswith(("A", "B")) and len(name) - 1 >= 3:
                add_alias(name[:-1], code)

        # 唯一性校验：一个别名指向多只股票 -> 直接丢弃（歧义即弃）。
        # 规范名优先级最高：即使与别的派生别名撞车，也保留规范名本身。
        final_aliases: dict[str, str] = {}
        for alias, codes in alias_targets.items():
            if len(codes) == 1:
                final_aliases[alias] = next(iter(codes))
            elif alias in official_alias:
                final_aliases[alias] = official_alias[alias]

        # 回填 StockInfo.aliases（保持稳定顺序）
        aliases_by_code: dict[str, list[str]] = {code: [] for code in raw_infos}
        for alias, code in final_aliases.items():
            aliases_by_code[code].append(alias)
        for code, info in raw_infos.items():
            derived = sorted(a for a in aliases_by_code[code] if a != _upper_ascii(info.name))
            self._by_code[code] = StockInfo(
                code=info.code,
                name=info.name,
                market=info.market,
                pinyin=_full_pinyin(info.name),
                aliases=tuple(derived),
            )

        self._alias_to_code: dict[str, str] = {
            alias: code for alias, code in final_aliases.items()
        }
        # 2 字别名不参与字典树（避免“天气”式误报）——但人工别名表里的 2 字
        # 别名(茅台/招行/宁王/海王…)是明确指定，仍然参与。
        manual_upper = {_upper_ascii(_normalize_name(a)) for a in manual}
        self._trie_aliases: dict[str, str] = {}
        for alias, code in final_aliases.items():
            length = len(alias)
            if length >= 3 or alias in manual_upper or alias in short_alias_ok:
                self._trie_aliases[alias] = code

        self._trie: dict = {}
        for alias, code in self._trie_aliases.items():
            node = self._trie
            for ch in alias:
                node = node.setdefault(ch, {})
            node[None] = code

        # 拼音缩写索引：自动缩写（>=3，歧义丢弃）+ 人工表（优先）
        self._abbr: dict[str, str] = {}
        ambiguous: set[str] = set()
        for code, info in raw_infos.items():
            abbr = _upper_ascii(_initials(info.name))
            if len(abbr) < 3:
                continue
            existing = self._abbr.get(abbr)
            if existing is not None and existing != code:
                ambiguous.add(abbr)
                continue
            self._abbr[abbr] = code
        for abbr in ambiguous:
            self._abbr.pop(abbr, None)

        manual_abbr_codes: dict[str, set[str]] = {}
        for abbr, target in (manual_pinyin or {}).items():
            abbr = _upper_ascii(_normalize(abbr))
            code = self._resolve_target(target)
            if not abbr or not code or len(abbr) < 3:
                continue
            manual_abbr_codes.setdefault(abbr, set()).add(code)
        for abbr, codes in manual_abbr_codes.items():
            if len(codes) == 1:
                self._abbr[abbr] = next(iter(codes))
            else:
                self._abbr.pop(abbr, None)

        self._stocks: tuple[StockInfo, ...] = tuple(self._by_code.values())

    # ------------------------------------------------------------------
    # 构建
    # ------------------------------------------------------------------
    def _resolve_target(self, target: str) -> Optional[str]:
        """把人工表的值（名称或代码）解析成目录里的代码。"""
        target = _normalize(target)
        if not target:
            return None
        if target in self._by_code:
            return target
        return self._name_to_code.get(_upper_ascii(_normalize_name(target)))

    @classmethod
    def load(cls, csv_path: str | None = None) -> "StockCatalog":
        """读取 CSV 构建目录；同一路径只构建一次（类级缓存）。"""
        path = Path(csv_path) if csv_path else DEFAULT_CSV_PATH
        try:
            key = str(path.resolve())
        except OSError:  # pragma: no cover - 极端路径异常
            key = str(path)
        with cls._lock:
            cached = cls._instances.get(key)
            if cached is not None:
                cls._instance = cached
                return cached
            if not path.exists():
                raise FileNotFoundError(f"股票目录不存在: {path}")
            catalog = cls._build_from_csv(path)
            cls._instances[key] = catalog
            cls._instance = catalog
            return catalog

    @classmethod
    def _build_from_csv(cls, path: Path) -> "StockCatalog":
        stocks: list[StockInfo] = []
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                code = _normalize(str(row.get("code") or ""))
                name = _normalize(str(row.get("name") or ""))
                market = _normalize(str(row.get("market") or ""))
                if not code or not name:
                    continue
                name = _repair_snapshot_name(code, name)
                stocks.append(StockInfo(code=code, name=name, market=market))

        # 港股/美股常用标的：仅在 A 股目录不存在同名时追加
        existing_names = {_upper_ascii(_normalize_name(s.name)) for s in stocks}
        for name, meta in _OVERSEAS.items():
            if _upper_ascii(name) in existing_names:
                continue
            stocks.append(StockInfo(
                code=str(meta["code"]),
                name=name,
                market=str(meta["market"]),
                aliases=tuple(meta.get("aliases") or ()),
            ))

        json_aliases = cls._read_json_aliases(path.parent / "stock_aliases.json")
        return cls(
            stocks,
            manual_aliases=MANUAL_ALIASES,
            manual_pinyin=MANUAL_PINYIN,
            json_aliases=json_aliases,
        )

    @staticmethod
    def _read_json_aliases(path: Path) -> dict[str, str]:
        """读取可选的额外别名文件；格式 ``{"别名": "代码"}``，不存在则忽略。"""
        if not path.exists():
            return {}
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v) for k, v in data.items()}

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def get(self, code: str) -> Optional[StockInfo]:
        """按代码精确查询。"""
        return self._by_code.get(_normalize(code))

    def lookup_alias(self, alias: str) -> Optional[StockInfo]:
        """按名称/别名/代码查询（大小写不敏感，用于旧 API）。"""
        alias = _normalize(alias)
        if not alias:
            return None
        info = self._by_code.get(alias)
        if info:
            return info
        code = self._alias_to_code.get(_upper_ascii(_normalize_name(alias)))
        if code is None and alias:
            code = self._abbr.get(_upper_ascii(alias))
        return self._by_code.get(code) if code else None

    def search(self, query: str, limit: int = 10) -> list[StockInfo]:
        """模糊搜索：代码 / 名称 / 别名 / 拼音 / 拼音缩写，按相关度排序。"""
        q = _upper_ascii(_normalize_name(query))
        if not q:
            return []
        scored: list[tuple[tuple[int, int, str], StockInfo]] = []
        abbr_code = self._abbr.get(_upper_ascii(query))
        for info in self._stocks:
            name_key = _upper_ascii(info.name)
            code_key = _upper_ascii(info.code)
            aliases = [_upper_ascii(a) for a in info.aliases]
            pinyin_key = info.pinyin.upper()

            if q == code_key or q == name_key or q in aliases:
                score = 0
            elif code_key.startswith(q) or name_key.startswith(q) or pinyin_key.startswith(q):
                score = 1
            elif q in name_key or any(a.startswith(q) for a in aliases):
                score = 2
            elif q in pinyin_key or any(q in a for a in aliases):
                score = 3
            elif abbr_code and abbr_code == info.code:
                score = 1
            else:
                continue
            scored.append(((score, len(info.name), info.code), info))
        scored.sort(key=lambda item: item[0])
        return [info for _, info in scored[:max(0, limit)]]

    # ------------------------------------------------------------------
    # 匹配
    # ------------------------------------------------------------------
    def match(self, text: str) -> list[StockMatch]:
        """从任意文本中提取股票，按代码聚合计数。"""
        if not text:
            return []
        text = _normalize(text)
        results: dict[str, StockMatch] = {}

        def add(code: str, name: str, market: str, alias: str) -> None:
            existing = results.get(code)
            if existing is None:
                results[code] = StockMatch(code=code, name=name, market=market,
                                           count=1, matched=[alias])
            else:
                existing.count += 1
                if alias not in existing.matched:
                    existing.matched.append(alias)

        # 1) 字典树扫描：每个位置取最长匹配，命中后跳过整个名称
        trie = self._trie
        n = len(text)
        i = 0
        while i < n:
            node = trie.get(text[i])
            if node is None and text[i].isascii():
                node = trie.get(text[i].upper())
            if node is None:
                i += 1
                continue
            j = i + 1
            best_code: Optional[str] = node.get(None)
            best_len = j - i if best_code else 0
            while j < n:
                ch = text[j]
                nxt = node.get(ch)
                if nxt is None and ch.isascii():
                    nxt = node.get(ch.upper())
                if nxt is None:
                    break
                node = nxt
                j += 1
                code = node.get(None)
                if code:
                    best_code, best_len = code, j - i
            if best_code and self._boundary_ok(text, i, i + best_len):
                alias = text[i:i + best_len]
                info = self._by_code[best_code]
                add(info.code, info.name, info.market, alias)
                i += best_len
            else:
                i += 1

        # 2) 6 位代码
        for match in _CODE_PATTERN.finditer(text):
            code = match.group(1)
            info = self._by_code.get(code)
            if info is not None:
                add(info.code, info.name, info.market, code)
            else:
                add(code, code, _market_of_code(code), code)

        # 3) 拼音/英文缩写：大小写敏感 + 词边界
        if self._abbr:
            for token in re.finditer(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9]*", text):
                code = self._abbr.get(token.group(0))
                if code is None:
                    continue
                info = self._by_code.get(code)
                if info is not None:
                    add(info.code, info.name, info.market, token.group(0))

        return list(results.values())

    def match_codes(self, text: str) -> list[StockMatch]:
        """只匹配 6 位代码（供旧 API ``extract_stock_codes`` 使用）。"""
        if not text:
            return []
        text = _normalize(text)
        found: dict[str, StockMatch] = {}
        for match in _CODE_PATTERN.finditer(text):
            code = match.group(1)
            info = self._by_code.get(code)
            name = info.name if info else code
            market = info.market if info else _market_of_code(code)
            existing = found.get(code)
            if existing is None:
                found[code] = StockMatch(code=code, name=name, market=market,
                                         count=1, matched=[code])
            else:
                existing.count += 1
        return list(found.values())

    @staticmethod
    def _boundary_ok(text: str, start: int, end: int) -> bool:
        """ASCII 名（如 ``ST海王``）前后不能紧邻 ASCII 字母数字，避免嵌入英文单词。"""
        if start > 0 and text[start].isascii() and text[start].isalnum():
            prev = text[start - 1]
            if prev.isascii() and prev.isalnum():
                return False
        if end < len(text) and text[end - 1].isascii() and text[end - 1].isalnum():
            nxt = text[end]
            if nxt.isascii() and nxt.isalnum():
                return False
        return True

    # ------------------------------------------------------------------
    def __len__(self) -> int:
        return len(self._by_code)

    def __iter__(self) -> Iterator[StockInfo]:
        return iter(self._stocks)

    def __contains__(self, code: object) -> bool:
        return isinstance(code, str) and _normalize(code) in self._by_code

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"<StockCatalog stocks={len(self)} aliases={len(self._alias_to_code)}>"
