"""中文财经情感词典引擎（默认离线、零第三方依赖）。

对外 API：

* :func:`split_sentences` —— 按中英文标点切句（保留 NGA 标签原文，仅切分）；
* :func:`score_text` —— 清理 NGA BBCode 后逐句打分，返回 ``SentimentScore``；
* :func:`clean_nga_text` —— 清理 NGA BBCode、保留中文正文。

打分流程（逐句）：

1. 词典最长匹配命中看多 / 看空词，基础权重：强 1.0 / 普通 0.5 / 弱 0.25；
2. 命中词前 6 字内出现否定词（奇数个）时翻转符号并乘 0.8；
3. 命中词前紧邻程度词乘 1.5；弱化词乘 0.6；
4. 问号句整体乘 0.7；含看多词的反问句（问号句且原始分为正）再乘 -0.5；
   感叹号句乘 1.1；
5. 各句累加后 ``tanh`` 压缩到 [-1, 1]，交给 ``contracts.label_from_score`` 映射五档。

目标：1000 字中文文本 < 20ms，全程不联网。
"""
from __future__ import annotations

import html
import math
import re
from typing import Dict, List, Tuple

try:  # 作为 src.analyzer.lexicon 导入（测试 / Web）
    from src.contracts import SentimentScore, label_from_score
except ImportError:  # pragma: no cover - cli.py 会把 src/ 直接加入 sys.path
    from contracts import SentimentScore, label_from_score


# ============================================================
# 权重档位
# ============================================================
STRONG: float = 1.0
NORMAL: float = 0.5
WEAK: float = 0.25


# ============================================================
# 看多词典（词 -> 基础权重）
# ============================================================
BULLISH_WORDS: Dict[str, float] = {
    # —— 强看多 ——
    "涨停": STRONG,
    "涨停潮": STRONG,
    "一字板": STRONG,
    "主升浪": STRONG,
    "牛回速归": STRONG,
    "起飞": STRONG,
    "梭哈": STRONG,
    "翻倍": STRONG,
    "突破": STRONG,
    "新高": STRONG,
    "反包": STRONG,
    "妖股": STRONG,
    "连板": STRONG,
    "打板": STRONG,
    "抢筹": STRONG,
    "封板": STRONG,
    "秒板": STRONG,
    "暴涨": STRONG,
    "大赚": STRONG,
    "爆赚": STRONG,
    "供不应求": STRONG,
    "国产替代": STRONG,
    "困境反转": STRONG,
    "超预期": STRONG,
    "业绩预增": STRONG,
    # —— 普通看多 ——
    "加仓": NORMAL,
    "满仓": NORMAL,
    "抄底": NORMAL,
    "买入": NORMAL,
    "增持": NORMAL,
    "回购": NORMAL,
    "利好": NORMAL,
    "低吸": NORMAL,
    "格局": NORMAL,
    "拿住": NORMAL,
    "看多": NORMAL,
    "看好": NORMAL,
    "做多": NORMAL,
    "上车": NORMAL,
    "红盘": NORMAL,
    "放量上涨": NORMAL,
    "金叉": NORMAL,
    "底部": NORMAL,
    "价值洼地": NORMAL,
    "补涨": NORMAL,
    "龙头": NORMAL,
    "中军": NORMAL,
    "净流入": NORMAL,
    "订单饱满": NORMAL,
    "涨价": NORMAL,
    "政策支持": NORMAL,
    "景气度": NORMAL,
    "牛市": NORMAL,
    "牛股": NORMAL,
    "慢牛": NORMAL,
    "赚钱": NORMAL,
    "吃肉": NORMAL,
    "不错": NORMAL,
    "给力": NORMAL,
    "低估": NORMAL,
    "大涨": NORMAL,
    # —— 弱看多 ——
    "反弹": WEAK,
    "企稳": WEAK,
    "回暖": WEAK,
    "翻红": WEAK,
    "上涨": WEAK,
    "红": WEAK,
    "涨": WEAK,
    "冲": WEAK,
    "干": WEAK,
    "牛": WEAK,
    "稳": WEAK,
}


# ============================================================
# 看空词典（词 -> 基础权重）
# ============================================================
BEARISH_WORDS: Dict[str, float] = {
    # —— 强看空 ——
    "跌停": STRONG,
    "跳水": STRONG,
    "砸盘": STRONG,
    "核按钮": STRONG,
    "暴雷": STRONG,
    "爆雷": STRONG,
    "退市": STRONG,
    "立案调查": STRONG,
    "杀猪盘": STRONG,
    "骗炮": STRONG,
    "诱多": STRONG,
    "腰斩": STRONG,
    "崩盘": STRONG,
    "踩踏": STRONG,
    "流动性危机": STRONG,
    "大面": STRONG,
    "商誉减值": STRONG,
    "业绩预亏": STRONG,
    "ST": STRONG,
    "暴跌": STRONG,
    "爆仓": STRONG,
    "强平": STRONG,
    # —— 普通看空 ——
    "割肉": NORMAL,
    "套牢": NORMAL,
    "站岗": NORMAL,
    "阴跌": NORMAL,
    "清仓": NORMAL,
    "减仓": NORMAL,
    "止损": NORMAL,
    "利空": NORMAL,
    "破发": NORMAL,
    "破净": NORMAL,
    "减持": NORMAL,
    "解禁": NORMAL,
    "监管问询": NORMAL,
    "出货": NORMAL,
    "接盘": NORMAL,
    "高开低走": NORMAL,
    "放量下跌": NORMAL,
    "死叉": NORMAL,
    "顶部": NORMAL,
    "泡沫": NORMAL,
    "高估": NORMAL,
    "亏损": NORMAL,
    "恐慌": NORMAL,
    "产能过剩": NORMAL,
    "价格战": NORMAL,
    "跑路": NORMAL,
    "熊市": NORMAL,
    "大跌": NORMAL,
    "新低": NORMAL,
    "破位": NORMAL,
    "深套": NORMAL,
    "亏钱": NORMAL,
    "净流出": NORMAL,
    "跑": NORMAL,
    "炸板": NORMAL,
    # —— 弱看空 ——
    "下跌": WEAK,
    "回调": WEAK,
    "调整": WEAK,
    "韭菜": WEAK,
    "内卷": WEAK,
    "跌": WEAK,
    "亏": WEAK,
    "熊": WEAK,
    "崩": WEAK,
}


# ============================================================
# 修饰词 / 否定词 / 风险提示词
# ============================================================
INTENSIFIERS: Tuple[str, ...] = (
    "极度", "超级", "非常", "特别", "严重", "疯狂", "彻底",
    "史诗级", "历史性", "天量", "大幅", "巨幅", "爆", "巨", "大",
)

WEAKENERS: Tuple[str, ...] = (
    "有点", "稍微", "小幅", "略微", "可能", "也许", "或许", "感觉",
)

NEGATORS: Tuple[str, ...] = (
    "不", "没", "没有", "别", "勿", "莫", "并非", "不是", "难以",
    "无法", "尚未", "未", "拒绝", "不再", "绝不", "并不",
)

# 风险提示词：权重 > 0 的兼作弱看空信号；权重 0 的只用于降置信度。
RISK_WORDS: Dict[str, float] = {
    "风险": WEAK,
    "谨慎": WEAK,
    "小心": WEAK,
    "注意": 0.0,
    "别追": NORMAL,
    "别碰": NORMAL,
    "观望": WEAK,
    "仓位": 0.0,
    "止损": NORMAL,
    "免责": 0.0,
}


# ============================================================
# 打分参数
# ============================================================
_NEGATION_WINDOW: int = 6      # 否定词作用窗口（其后 6 字内的情感词）
_NEGATION_FACTOR: float = 0.8
_INTENSIFIER_FACTOR: float = 1.5
_WEAKENER_FACTOR: float = 0.6
_MODIFIER_GAP: int = 2         # 程度词与情感词之间允许的字数间隔
_QUESTION_FACTOR: float = 0.7
_EXCLAMATION_FACTOR: float = 1.1
_RHETORICAL_FACTOR: float = -0.5


# 单字口语词仅在“词边界”成立时才算命中，避免“干扰”“跑步”之类误报。
_BOUNDARY_ONLY = {"冲", "干", "跑", "牛", "熊"}
_BOUNDARY_CHARS = set(" \t\r\n，。！？；：、,.!?;:…~～-—\"'“”‘’（）()【】[]{}<>《》")
_SLANG_TAIL = set("了啦呀吧啊哦")


def _build_term_index() -> Dict[str, List[Tuple[str, str, float, bool]]]:
    """构造「首字 -> 候选词」索引，候选按词长降序，供最长匹配使用。"""
    index: Dict[str, List[Tuple[str, str, float, bool]]] = {}

    def add(term: str, kind: str, weight: float, boundary_only: bool = False) -> None:
        if not term:
            return
        index.setdefault(term[0], []).append((term, kind, weight, boundary_only))

    for term, weight in BULLISH_WORDS.items():
        add(term, "bullish", weight, term in _BOUNDARY_ONLY)
    for term, weight in BEARISH_WORDS.items():
        add(term, "bearish", weight, term in _BOUNDARY_ONLY)
    for term in INTENSIFIERS:
        add(term, "intensifier", 0.0)
    for term in WEAKENERS:
        add(term, "weakener", 0.0)
    for term in NEGATORS:
        add(term, "negator", 0.0)
    for term, weight in RISK_WORDS.items():
        if term in BULLISH_WORDS or term in BEARISH_WORDS:
            continue
        add(term, "bearish" if weight > 0 else "risk", weight)
    for bucket in index.values():
        bucket.sort(key=lambda item: len(item[0]), reverse=True)
    return index


_TERM_INDEX = _build_term_index()


# ============================================================
# 文本清理与切句
# ============================================================
_QUOTE_BLOCK_RE = re.compile(r"\[quote[^\]]*\].*?\[/quote\]", re.IGNORECASE | re.DOTALL)
_BBCODE_RE = re.compile(r"\[/?[A-Za-z][^\[\]]{0,80}\]")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_SPLIT_RE = re.compile(r"[。.！？!?；;\n\r]+")
_SENTENCE_DELIMS = set("。.！？!?；;\n\r")


def clean_nga_text(text: str) -> str:
    """清理 NGA BBCode，保留中文正文。

    处理 ``[s:ac:xxx]``、``[b]...[/b]``、``[url]...[/url]``、``[tid=...]``
    等标签；``[quote]...[/quote]`` 为引用内容，整段丢弃。
    """
    if not text:
        return ""
    cleaned = html.unescape(str(text)).replace("\xa0", " ")
    # 引用块整段移除（可能嵌套，循环两次兜底）
    for _ in range(2):
        cleaned = _QUOTE_BLOCK_RE.sub(" ", cleaned)
    cleaned = _BBCODE_RE.sub(" ", cleaned)
    return _MULTI_SPACE_RE.sub(" ", cleaned).strip()


def split_sentences(text: str) -> List[str]:
    """按中英文句号、问号、感叹号、换行、分号切句，过滤空句。

    不对 NGA 标签做任何清理，保留切分前的原文。
    """
    if not text:
        return []
    return [part.strip() for part in _SPLIT_RE.split(str(text)) if part.strip()]


def _has_text_content(value: str) -> bool:
    """判断片段是否含有非标点、非空白内容。"""
    return any((char not in _SENTENCE_DELIMS) and (not char.isspace()) for char in value)


def _split_scored(text: str) -> List[str]:
    """内部切句：保留句末标点，便于识别问号 / 感叹号语气。"""
    if not text:
        return []
    chunks: List[str] = []
    buffer: List[str] = []
    total = len(text)
    for index, char in enumerate(text):
        buffer.append(char)
        if char not in _SENTENCE_DELIMS:
            continue
        next_char = text[index + 1] if index + 1 < total else ""
        if next_char in _SENTENCE_DELIMS:
            continue
        chunk = "".join(buffer).strip()
        buffer = []
        if _has_text_content(chunk):
            chunks.append(chunk)
    tail = "".join(buffer).strip()
    if _has_text_content(tail):
        chunks.append(tail)
    return chunks


# ============================================================
# 命中与打分
# ============================================================
def _is_cjk(char: str) -> bool:
    return "\u4e00" <= char <= "\u9fff"


def _right_boundary_ok(text: str, end: int) -> bool:
    """单字口语词的右边界判断：句末、标点、语气词或非中文字符。"""
    if end >= len(text):
        return True
    char = text[end]
    return char in _BOUNDARY_CHARS or char in _SLANG_TAIL or not _is_cjk(char)


def _tokenize(text: str) -> List[Tuple[int, int, str, str, float]]:
    """最长匹配分词，返回 ``(start, end, kind, term, weight)`` 事件列表。"""
    events: List[Tuple[int, int, str, str, float]] = []
    index = _TERM_INDEX
    total = len(text)
    position = 0
    while position < total:
        candidates = index.get(text[position])
        if not candidates:
            position += 1
            continue
        matched = False
        for term, kind, weight, boundary_only in candidates:
            end = position + len(term)
            if end > total or not text.startswith(term, position):
                continue
            if boundary_only and not _right_boundary_ok(text, end):
                continue
            events.append((position, end, kind, term, weight))
            position = end
            matched = True
            break
        if not matched:
            position += 1
    return events


def _has_modifier(sentence: str, position: int, vocabulary: Tuple[str, ...], max_gap: int) -> bool:
    """判断 ``position`` 之前是否紧邻某个程度词。"""
    start = max(0, position - 6)
    window = sentence[start:position]
    for word in vocabulary:
        index = window.rfind(word)
        if index < 0:
            continue
        allowed_gap = 0 if len(word) == 1 else max_gap
        if len(window) - (index + len(word)) <= allowed_gap:
            return True
    return False


def _score_sentence(sentence: str) -> Tuple[float, List[Tuple[str, float]], int, bool]:
    """对单句打分，返回 ``(原始分, 命中列表, 风险词次数, 是否反问)``。"""
    events = _tokenize(sentence)
    if not events:
        return 0.0, [], 0, False

    negator_ends = [event[1] for event in events if event[2] == "negator"]
    raw = 0.0
    hits: List[Tuple[str, float]] = []
    risk_hits = 0

    for position, _end, kind, term, weight in events:
        if kind == "risk":
            risk_hits += 1
            continue
        if kind not in ("bullish", "bearish"):
            continue

        signed = weight if kind == "bullish" else -weight
        negated = sum(
            1
            for negator_end in negator_ends
            if negator_end <= position and position - negator_end <= _NEGATION_WINDOW
        )
        if negated % 2 == 1:
            signed = -signed * _NEGATION_FACTOR
        if _has_modifier(sentence, position, INTENSIFIERS, _MODIFIER_GAP):
            signed *= _INTENSIFIER_FACTOR
        elif _has_modifier(sentence, position, WEAKENERS, _MODIFIER_GAP):
            signed *= _WEAKENER_FACTOR

        raw += signed
        hits.append((term, signed))
        if term in RISK_WORDS:
            risk_hits += 1

    is_question = "？" in sentence or "?" in sentence
    rhetorical = is_question and raw > 0.0 and any(value > 0.0 for _term, value in hits)
    if is_question:
        raw *= _QUESTION_FACTOR
    if rhetorical:
        raw *= _RHETORICAL_FACTOR
    if "！" in sentence or "!" in sentence:
        raw *= _EXCLAMATION_FACTOR
    return raw, hits, risk_hits, rhetorical


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _compute_confidence(
    clean_len: int,
    bullish_hits: int,
    bearish_hits: int,
    risk_hits: int,
    rhetorical: bool,
) -> float:
    """根据命中数、文本长度、多空冲突与风险提示计算 0.15~0.95 的置信度。"""
    hits = bullish_hits + bearish_hits
    if hits == 0:
        confidence = 0.15 if clean_len < 10 else 0.25
        if risk_hits and clean_len >= 10:
            confidence = 0.30
        return _clamp(confidence, 0.15, 0.95)

    confidence = 0.30 + 0.15 * min(hits, 4)
    if clean_len < 8:
        confidence *= 0.85
    elif clean_len > 300:
        confidence *= 0.90
    if bullish_hits > 0 and bearish_hits > 0:
        ratio = min(bullish_hits, bearish_hits) / max(bullish_hits, bearish_hits)
        confidence *= 1.0 - 0.30 * ratio
    if rhetorical:
        confidence *= 0.75
    if risk_hits:
        confidence *= max(0.85, 1.0 - 0.02 * risk_hits)
    return _clamp(confidence, 0.15, 0.95)


def score_text(text: str) -> SentimentScore:
    """对一条 NGA 帖子文本打分，返回 ``contracts.SentimentScore``。

    - ``score ∈ [-1, 1]``，``tanh`` 压缩；
    - ``confidence ∈ [0.15, 0.95]``；
    - ``label`` 使用 ``contracts.label_from_score``；
    - ``reasons`` 最多记录前 5 个命中词，如 ``"涨停(+)"``、``"套牢(-)"``。
    """
    raw_text = "" if text is None else str(text)
    cleaned = clean_nga_text(raw_text)
    if not cleaned:
        return SentimentScore(
            label=label_from_score(0.0),
            score=0.0,
            confidence=0.15,
            bullish_hits=0,
            bearish_hits=0,
            reasons=[],
            engine="lexicon",
        )

    total_raw = 0.0
    all_hits: List[Tuple[str, float]] = []
    risk_hits = 0
    rhetorical = False
    for sentence in _split_scored(cleaned):
        sentence_raw, hits, sentence_risk, sentence_rhetorical = _score_sentence(sentence)
        total_raw += sentence_raw
        all_hits.extend(hits)
        risk_hits += sentence_risk
        rhetorical = rhetorical or sentence_rhetorical

    score = math.tanh(total_raw)
    bullish_hits = sum(1 for _term, value in all_hits if value > 0.0)
    bearish_hits = sum(1 for _term, value in all_hits if value < 0.0)
    confidence = _compute_confidence(
        len(cleaned), bullish_hits, bearish_hits, risk_hits, rhetorical
    )
    reasons = [
        f"{term}({'+' if value > 0.0 else '-'})" for term, value in all_hits[:5]
    ]
    return SentimentScore(
        label=label_from_score(score),
        score=round(score, 4),
        confidence=round(confidence, 4),
        bullish_hits=bullish_hits,
        bearish_hits=bearish_hits,
        reasons=reasons,
        engine="lexicon",
    )


__all__ = [
    "BULLISH_WORDS",
    "BEARISH_WORDS",
    "INTENSIFIERS",
    "WEAKENERS",
    "NEGATORS",
    "RISK_WORDS",
    "clean_nga_text",
    "split_sentences",
    "score_text",
]
