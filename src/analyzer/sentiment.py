"""情感分析模块：离线词典引擎（默认）+ 可选 LLM 增强 + 旧版兼容接口。

设计要点
--------
* :class:`SentimentEngine` 默认只走 ``lexicon.score_text``，不联网、不依赖 API Key；
* :class:`LLMClient` 保留旧签名（``web/app.py`` 与 ``src/monitor/realtime.py`` 在用），
  任何失败都返回中性结果，绝不向上抛异常；
* :class:`SentimentAggregator` 保留旧 ``aggregate()`` 返回字段，Web/CLI 直接消费；
* 新版数据结构统一使用 ``src.contracts.SentimentScore``。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

try:  # 作为 src.analyzer.sentiment 导入
    from src.analyzer.lexicon import score_text
    from src.contracts import SentimentScore, label_from_score
except ImportError:  # pragma: no cover - cli.py 会把 src/ 直接加入 sys.path
    from analyzer.lexicon import score_text
    from contracts import SentimentScore, label_from_score

_LOGGER = logging.getLogger(__name__)


# ============================================================
# 旧版数据结构（保持中文 value 与字段名，Web 直接使用）
# ============================================================
class SentimentType(Enum):
    """五档情感类型；``value`` 为中文，Web 层直接展示。"""

    BULLISH = "看涨"                # 强烈看涨
    SLIGHTLY_BULLISH = "轻度看涨"
    NEUTRAL = "中性"
    SLIGHTLY_BEARISH = "轻度看跌"
    BEARISH = "看跌"                # 强烈看跌


@dataclass
class SentimentResult:
    """旧版情感分析结果（LLM / 兼容层使用）。"""

    sentiment: SentimentType
    confidence: float                                   # 0-1
    reasoning: str = ""
    mentioned_stocks: List[str] = field(default_factory=list)
    key_points: List[str] = field(default_factory=list)


_SENTIMENT_TEXT_MAP: Dict[str, SentimentType] = {
    # 中文五档
    "强烈看涨": SentimentType.BULLISH,
    "看涨": SentimentType.BULLISH,
    "轻度看涨": SentimentType.SLIGHTLY_BULLISH,
    "中性": SentimentType.NEUTRAL,
    "轻度看跌": SentimentType.SLIGHTLY_BEARISH,
    "看跌": SentimentType.BEARISH,
    "强烈看跌": SentimentType.BEARISH,
    # contracts 英文标签
    "strong_bullish": SentimentType.BULLISH,
    "bullish": SentimentType.BULLISH,
    "neutral": SentimentType.NEUTRAL,
    "bearish": SentimentType.BEARISH,
    "strong_bearish": SentimentType.BEARISH,
}

# LLM 五档 -> 连续分（保持强弱顺序，并落在 label_from_score 对应区间）
_SENTIMENT_SCORE: Dict[SentimentType, float] = {
    SentimentType.BULLISH: 0.55,
    SentimentType.SLIGHTLY_BULLISH: 0.30,
    SentimentType.NEUTRAL: 0.0,
    SentimentType.SLIGHTLY_BEARISH: -0.30,
    SentimentType.BEARISH: -0.55,
}


# ============================================================
# 通用小工具
# ============================================================
def _clamp(value: float, low: float, high: float) -> float:
    """把数值截断到 [low, high]。"""
    return max(low, min(high, value))


def _safe_float(value: Any, default: float = 0.0) -> float:
    """尽力把任意值转成 float，失败返回默认值。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_str_list(value: Any) -> List[str]:
    """把任意值规整为去空的字符串列表。"""
    if not isinstance(value, (list, tuple, set)):
        return []
    result: List[str] = []
    for item in value:
        text = str(item).strip()
        if text:
            result.append(text)
    return result


def _coerce_sentiment(value: Any) -> Optional[SentimentType]:
    """把中文 / 英文标签或枚举值转成 ``SentimentType``，无法识别时返回 None。"""
    if isinstance(value, SentimentType):
        return value
    if isinstance(value, str):
        return _SENTIMENT_TEXT_MAP.get(value.strip())
    return None


def _as_sentiment_type(value: Any) -> SentimentType:
    """同 :func:`_coerce_sentiment`，无法识别时降级为中性。"""
    return _coerce_sentiment(value) or SentimentType.NEUTRAL


def _neutral_result(reasoning: str) -> SentimentResult:
    """构造一个置信度为 0 的中性结果（失败兜底）。"""
    return SentimentResult(
        sentiment=SentimentType.NEUTRAL,
        confidence=0.0,
        reasoning=reasoning,
        mentioned_stocks=[],
        key_points=[],
    )


# ============================================================
# LLM 客户端（保留旧 API）
# ============================================================
class LLMClient:
    """MiniMax（OpenAI 兼容 HTTP 接口）情感分析客户端。

    未配置 ``MINIMAX_API_KEY`` 或 ``openai`` 初始化失败时 ``is_available()`` 返回
    False，所有分析方法都会返回中性结果而不是抛异常。
    """

    DEFAULT_BASE_URL = "https://api.minimaxi.com/v1"
    DEFAULT_MODEL = "MiniMax-M2.7"
    MAX_RETRIES = 2          # 首次失败后再重试 2 次
    RETRY_DELAY = 0.5        # 秒；指数退避

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
    ) -> None:
        """api_key 默认读取 ``MINIMAX_API_KEY`` 环境变量。"""
        self.api_key: str = api_key or os.getenv("MINIMAX_API_KEY") or ""
        self.base_url: str = base_url or os.getenv("MINIMAX_BASE_URL") or self.DEFAULT_BASE_URL
        self.model: str = model or os.getenv("MINIMAX_MODEL") or self.DEFAULT_MODEL
        self.client: Optional[Any] = None
        self._init_error: str = ""

        if not self.api_key:
            self._init_error = "未配置 MINIMAX_API_KEY"
            return
        try:
            from openai import OpenAI

            self.client = OpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
                timeout=10.0,
                max_retries=0,
            )
        except Exception as exc:  # pragma: no cover - 取决于运行环境
            self.client = None
            self._init_error = f"openai 初始化失败：{exc}"

    def is_available(self) -> bool:
        """LLM 是否可用（有 Key 且客户端初始化成功）。"""
        return self.client is not None and bool(self.api_key)

    def analyze_sentiment(
        self, text: str, context: Optional[str] = None
    ) -> SentimentResult:
        """分析文本情感；失败重试 2 次后返回中性结果，从不抛异常。"""
        text = "" if text is None else str(text)
        if not text.strip():
            return _neutral_result("文本为空，返回中性")
        if not self.is_available():
            return _neutral_result(self._init_error or "LLM 不可用，返回中性")

        prompt = self._build_sentiment_prompt(text, context)
        last_error = ""
        for attempt in range(self.MAX_RETRIES + 1):
            try:
                content = self._chat_completion(prompt)
                parsed = self._parse_content(content)
                if parsed is None:
                    raise ValueError("LLM 返回内容不是可解析的 JSON")
                return parsed
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                _LOGGER.warning(
                    "LLM 情感分析失败（第 %s/%s 次）：%s",
                    attempt + 1,
                    self.MAX_RETRIES + 1,
                    last_error,
                )
                if attempt < self.MAX_RETRIES:
                    time.sleep(self.RETRY_DELAY * (attempt + 1))
        return _neutral_result(f"LLM 调用失败，已返回中性：{last_error}")

    def batch_analyze(self, posts: List[str]) -> List[SentimentResult]:
        """批量分析（保留旧 API，monitor / CLI 在用）。"""
        results: List[SentimentResult] = []
        total = len(posts)
        for index, post in enumerate(posts):
            _LOGGER.info("分析第 %s/%s 条帖子...", index + 1, total)
            results.append(self.analyze_sentiment(post))
        return results

    def _chat_completion(self, prompt: str) -> str:
        """调用 MiniMax 对话接口，返回原始文本（便于单测替换）。"""
        if self.client is None:
            raise RuntimeError(self._init_error or "LLM 客户端未初始化")
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {
                    "role": "system",
                    "content": "你是一名严谨的 A 股散户论坛情感分析师，只输出 JSON。",
                },
                {"role": "user", "content": prompt},
            ],
            temperature=0.3,
        )
        if not response or not getattr(response, "choices", None):
            return ""
        message = response.choices[0].message
        return getattr(message, "content", "") or ""

    def _build_sentiment_prompt(self, text: str, context: Optional[str]) -> str:
        """构建情感分析提示词。"""
        context_part = f"\n上下文：{context}" if context else ""
        return f"""请分析以下 NGA 大时代板块帖子的投资情感倾向。

帖子内容：
{text}
{context_part}

请只输出 JSON：
{{
    "sentiment": "看涨/轻度看涨/中性/轻度看跌/看跌",
    "confidence": 0.85,
    "reasoning": "分析理由...",
    "mentioned_stocks": ["贵州茅台", "比亚迪"],
    "key_points": ["观点1", "观点2"]
}}

分析维度：
1. 整体看涨/看跌倾向；
2. 情绪强度（confidence，0-1）；
3. 提到的 A 股股票名称或代码；
4. 关键观点，最多 5 条。"""

    def _parse_content(self, content: Optional[str]) -> Optional[SentimentResult]:
        """健壮解析 LLM 输出：去思考标签、```json 围栏，取第一个 { 到最后一个 }。"""
        if not content:
            return None
        text = str(content).strip()
        text = re.sub(r"<[^<>]{1,200}>", "", text)      # MiniMax 思考标签
        text = re.sub(r"```[A-Za-z0-9_-]*", "", text)   # ```json / ``` 围栏
        text = text.strip()
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            data = json.loads(text[start:end + 1])
        except (ValueError, TypeError):
            return None
        if not isinstance(data, dict):
            return None
        return self._parse_result(data)

    def _parse_result(self, result: Dict[str, Any]) -> SentimentResult:
        """把 LLM 返回的 dict 转成 ``SentimentResult``。"""
        sentiment = _coerce_sentiment(result.get("sentiment")) or SentimentType.NEUTRAL
        confidence = _clamp(_safe_float(result.get("confidence"), 0.5), 0.0, 1.0)
        return SentimentResult(
            sentiment=sentiment,
            confidence=confidence,
            reasoning=str(result.get("reasoning", "") or "").strip(),
            mentioned_stocks=_safe_str_list(result.get("mentioned_stocks")),
            key_points=_safe_str_list(result.get("key_points")),
        )


# ============================================================
# 旧版聚合器（Web / CLI 兼容）
# ============================================================
class SentimentAggregator:
    """旧版情感聚合器；返回字段与旧版完全一致。"""

    @staticmethod
    def aggregate(results: List[SentimentResult]) -> Dict[str, Any]:
        """聚合多条情感结果。

        返回字段：``total_posts``、``sentiment_distribution``、``bullish_ratio``、
        ``bearish_ratio``、``neutral_ratio``、``emotion_index``(0-100)、
        ``avg_confidence``、``market_emotion``(贪婪/恐惧/中性)、``top_stocks``；
        无结果时返回 ``{"error": "没有分析结果"}``。

        兼容 ``SentimentResult``、``contracts.SentimentScore`` 以及
        任意带 ``sentiment`` / ``label`` 属性的对象（如测试 Mock）。
        """
        if not results:
            return {"error": "没有分析结果"}

        total = len(results)
        counts: Dict[SentimentType, int] = {item: 0 for item in SentimentType}
        confidence_sum = 0.0
        stock_counter: Counter = Counter()

        for item in results:
            sentiment_value = getattr(item, "sentiment", None)
            if sentiment_value is None:
                sentiment_value = getattr(item, "label", None)
            counts[_as_sentiment_type(sentiment_value)] += 1
            confidence_sum += _clamp(
                _safe_float(getattr(item, "confidence", 0.0), 0.0), 0.0, 1.0
            )
            stock_counter.update(
                _safe_str_list(getattr(item, "mentioned_stocks", None))
            )

        bullish = counts[SentimentType.BULLISH] + counts[SentimentType.SLIGHTLY_BULLISH]
        bearish = counts[SentimentType.BEARISH] + counts[SentimentType.SLIGHTLY_BEARISH]
        neutral = counts[SentimentType.NEUTRAL]
        emotion_index = _clamp(50.0 + (bullish - bearish) / total * 50.0, 0.0, 100.0)
        if emotion_index > 70.0:
            market_emotion = "贪婪"
        elif emotion_index < 30.0:
            market_emotion = "恐惧"
        else:
            market_emotion = "中性"

        return {
            "total_posts": total,
            "sentiment_distribution": {
                "strong_bullish": counts[SentimentType.BULLISH],
                "slightly_bullish": counts[SentimentType.SLIGHTLY_BULLISH],
                "neutral": neutral,
                "slightly_bearish": counts[SentimentType.SLIGHTLY_BEARISH],
                "strong_bearish": counts[SentimentType.BEARISH],
            },
            "bullish_ratio": bullish / total,
            "bearish_ratio": bearish / total,
            "neutral_ratio": neutral / total,
            "emotion_index": emotion_index,
            "avg_confidence": confidence_sum / total,
            "top_stocks": stock_counter.most_common(10),
            "market_emotion": market_emotion,
        }


# ============================================================
# 统一情感引擎（默认离线，可选 LLM）
# ============================================================
class SentimentEngine:
    """统一情感分析入口：默认离线词典，可选 LLM 增强。

    - ``use_llm=False``（默认）：只调用 :func:`lexicon.score_text`；
    - ``use_llm=True`` 且 ``llm.is_available()``：对长度 >= 80 的文本调用 LLM，
      结果映射为 ``SentimentScore``（``engine="hybrid"``）；失败自动回退词典；
    - 内置按文本 hash 的内存 LRU 缓存，批量分析不重复计算。
    """

    CACHE_MAX_SIZE = 512
    LLM_MIN_CHARS = 80

    def __init__(
        self, use_llm: bool = False, llm: Optional[LLMClient] = None
    ) -> None:
        """``llm`` 缺省时自动构造 ``LLMClient``（无 Key 时保持离线）。"""
        self.use_llm = bool(use_llm)
        self.llm = llm if llm is not None else LLMClient()
        self._cache: "OrderedDict[str, SentimentScore]" = OrderedDict()
        self._cache_lock = threading.Lock()

    def analyze(self, text: str, context: str = "") -> SentimentScore:
        """分析单条文本，命中缓存时直接返回同一对象。"""
        text = "" if text is None else str(text)
        context = "" if context is None else str(context)
        cache_key = self._cache_key(text, context)

        with self._cache_lock:
            cached = self._cache.get(cache_key)
            if cached is not None:
                self._cache.move_to_end(cache_key)
                return cached

        result = self._analyze_uncached(text, context)

        with self._cache_lock:
            self._cache[cache_key] = result
            self._cache.move_to_end(cache_key)
            while len(self._cache) > self.CACHE_MAX_SIZE:
                self._cache.popitem(last=False)
        return result

    def analyze_batch(self, texts: List[str]) -> List[SentimentScore]:
        """批量分析（顺序处理，复用 LRU 缓存）。"""
        return [self.analyze(text) for text in texts]

    def clear_cache(self) -> None:
        """清空内存缓存。"""
        with self._cache_lock:
            self._cache.clear()

    def _cache_key(self, text: str, context: str) -> str:
        """按「模式 + 上下文 + 文本」生成缓存 key。"""
        mode = "llm" if self.use_llm else "lex"
        payload = f"{mode}\x00{context}\x00{text}".encode("utf-8")
        return hashlib.sha1(payload).hexdigest()

    def _analyze_uncached(self, text: str, context: str) -> SentimentScore:
        """实际分析逻辑：LLM 可用且文本够长时优先，否则词典兜底。"""
        if (
            self.use_llm
            and self.llm is not None
            and len(text.strip()) >= self.LLM_MIN_CHARS
        ):
            try:
                if self.llm.is_available():
                    llm_result = self.llm.analyze_sentiment(text, context or None)
                    mapped = self._map_llm_result(llm_result)
                    if mapped is not None:
                        return mapped
            except Exception as exc:  # LLM 任何异常都回退词典
                _LOGGER.warning("LLM 情感分析异常，回退词典：%s", exc)
        return score_text(text)

    @staticmethod
    def _map_llm_result(result: Optional[SentimentResult]) -> Optional[SentimentScore]:
        """把 LLM 结果映射为 ``SentimentScore``；失败结果返回 None 以便回退。"""
        if result is None:
            return None

        sentiment = _coerce_sentiment(getattr(result, "sentiment", None))
        if sentiment is None:
            sentiment = _coerce_sentiment(getattr(result, "label", None))
        if sentiment is None:
            return None

        confidence = _safe_float(getattr(result, "confidence", 0.0), 0.0)
        if confidence <= 0.0:
            # LLMClient 失败时返回 confidence=0 的中性结果，交给词典兜底
            return None

        score = _SENTIMENT_SCORE.get(sentiment, 0.0)
        key_points = _safe_str_list(getattr(result, "key_points", None))[:5]
        reasoning = str(getattr(result, "reasoning", "") or "").strip()
        reasons = key_points or ([reasoning[:80]] if reasoning else [])
        return SentimentScore(
            label=label_from_score(score),
            score=score,
            confidence=round(_clamp(confidence, 0.05, 0.95), 4),
            bullish_hits=1 if score > 0.0 else 0,
            bearish_hits=1 if score < 0.0 else 0,
            reasons=reasons,
            engine="hybrid",
        )


__all__ = [
    "SentimentType",
    "SentimentResult",
    "LLMClient",
    "SentimentAggregator",
    "SentimentEngine",
]


# ============================================================
# main v3 兼容：股票级情感分析
# ============================================================
@dataclass
class StockSentiment:
    """股票级情感分析结果"""
    name: str
    code: str
    market: str
    bullish_posts: int = 0
    bearish_posts: int = 0
    neutral_posts: int = 0
    total_mentions: int = 0
    avg_sentiment_score: float = 0.0
    key_quotes: List[str] = None

    def __post_init__(self):
        if self.key_quotes is None:
            self.key_quotes = []

    @property
    def bullish_ratio(self) -> float:
        total = self.bullish_posts + self.bearish_posts + self.neutral_posts
        return self.bullish_posts / total if total > 0 else 0

    @property
    def bearish_ratio(self) -> float:
        total = self.bullish_posts + self.bearish_posts + self.neutral_posts
        return self.bearish_posts / total if total > 0 else 0


class StockSentimentAnalyzer:
    """股票级情感分析器"""

    def __init__(self, extractor, llm_client=None):
        self.extractor = extractor
        self.llm_client = llm_client

    def _get_context(self, text: str, stock_name: str, window: int = 50) -> str:
        """提取股票名称周围的上下文（第一处提及）"""
        idx = text.find(stock_name)
        if idx == -1:
            return text[:100]
        start = max(0, idx - window)
        end = min(len(text), idx + len(stock_name) + window)
        return text[start:end].strip()

    def _get_all_contexts(self, text: str, stock_name: str, window: int = 50) -> List[str]:
        """提取股票名称所有出现位置的上下文"""
        contexts = []
        start = 0
        while True:
            idx = text.find(stock_name, start)
            if idx == -1:
                break
            s = max(0, idx - window)
            e = min(len(text), idx + len(stock_name) + window)
            contexts.append(text[s:e].strip())
            start = idx + len(stock_name)
        return contexts

    def _analyze_context(self, context: str) -> Dict:
        """
        对单段上下文做情感分析
        返回: {"sentiment": "bullish|slightly_bullish|neutral|slightly_bearish|bearish", "score": float}
        """
        if not self.llm_client:
            return self._keyword_sentiment(context)

        try:
            prompt = f"""分析以下股票相关文本的情感倾向。

文本：{context}

请判断情感倾向，只从以下选项中选择一项：
- bullish（强烈看涨）
- slightly_bullish（轻度看涨）
- neutral（中性/无明显倾向）
- slightly_bearish（轻度看跌）
- bearish（强烈看跌）

以JSON格式输出：
{{"sentiment": "bullish", "score": 0.8}}

score范围：-1.0（极度看跌）到+1.0（极度看涨）"""

            response = self.llm_client.client.chat.completions.create(
                model="MiniMax-M2.7",
                messages=[
                    {"role": "system", "content": "你是股票情感分析专家。只输出JSON。"},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.3,
                max_tokens=100
            )
            content = response.choices[0].message.content.strip()
            import json, re
            content = re.sub(r'<[^>]+>', '', content)
            content = re.sub(r'^```json\s*', '', content, flags=re.MULTILINE)
            content = re.sub(r'^```\s*', '', content, flags=re.MULTILINE)
            brace_start = content.find('{')
            brace_end = content.rfind('}')
            if brace_start >= 0 and brace_end > brace_start:
                content = content[brace_start:brace_end+1]
            result = json.loads(content)
            return {
                "sentiment": result.get("sentiment", "neutral"),
                "score": result.get("score", 0.0)
            }
        except Exception as e:
            print(f"[情感分析失败] {e}")
            return self._keyword_sentiment(context)

    def _keyword_sentiment(self, context: str) -> Dict:
        """关键词情感分析（无LLM降级方案）"""
        bullish_words = ['涨', '涨停', '利好', '买入', '抄底', '看好', '爆发', '强势', '反弹', '突破', '新高']
        bearish_words = ['跌', '跌停', '利空', '卖出', '出货', '跑路', '崩盘', '弱势', '跌破', '新低', '套牢']

        context_lower = context.lower()
        bull_count = sum(1 for w in bullish_words if w in context_lower)
        bear_count = sum(1 for w in bearish_words if w in context_lower)

        if bull_count > bear_count:
            sentiment = "bullish" if bull_count - bear_count >= 2 else "slightly_bullish"
            score = min(0.9, 0.3 + (bull_count - bear_count) * 0.2)
        elif bear_count > bull_count:
            sentiment = "bearish" if bear_count - bull_count >= 2 else "slightly_bearish"
            score = max(-0.9, -0.3 - (bear_count - bull_count) * 0.2)
        else:
            sentiment = "neutral"
            score = 0.0

        return {"sentiment": sentiment, "score": score}

    def analyze(self, posts: List[str]) -> List[StockSentiment]:
        """
        分析帖子列表中每只股票的情感倾向
        """
        if not posts:
            return []

        from collections import defaultdict

        stock_sentiments = defaultdict(list)
        stock_info_map = {}

        for post in posts:
            stocks = self.extractor.extract(post)
            for stock in stocks:
                contexts = self._get_all_contexts(post, stock.name, window=50)
                for context in contexts:
                    sentiment = self._analyze_context(context)
                    stock_sentiments[stock.code].append({
                        "sentiment": sentiment["sentiment"],
                        "score": sentiment["score"],
                        "context": context,
                    })
                if stock.code not in stock_info_map:
                    stock_info_map[stock.code] = stock

        results = []
        for code, sentiments in stock_sentiments.items():
            agg = self._aggregate(code, sentiments)
            stock = stock_info_map.get(code)
            if stock:
                agg.name = stock.name
                agg.code = stock.code
                agg.market = stock.market
            results.append(agg)

        results.sort(key=lambda x: x.total_mentions, reverse=True)
        return results

    def _aggregate(self, code: str, sentiments: List[Dict]) -> StockSentiment:
        """汇总单只股票的所有情感分析结果"""
        bullish = bearish = neutral = 0
        total_score = 0.0
        key_quotes = []

        seen_contexts = set()
        for s in sentiments:
            ctx_key = s["context"][:30]
            if ctx_key in seen_contexts:
                continue
            seen_contexts.add(ctx_key)

            sentiment = s["sentiment"]
            if sentiment in ("bullish", "slightly_bullish"):
                bullish += 1
            elif sentiment in ("bearish", "slightly_bearish"):
                bearish += 1
            else:
                neutral += 1

            total_score += s["score"]

            if len(key_quotes) < 3:
                quote = s["context"].replace("\n", " ")
                if quote not in key_quotes:
                    key_quotes.append(quote)

        total = bullish + bearish + neutral
        avg_score = total_score / total if total > 0 else 0.0

        return StockSentiment(
            name="",
            code=code,
            market="",
            bullish_posts=bullish,
            bearish_posts=bearish,
            neutral_posts=neutral,
            total_mentions=total,
            avg_sentiment_score=avg_score,
            key_quotes=key_quotes,
        )
