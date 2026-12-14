"""SentimentEngine / LLMClient / SentimentAggregator 离线单元测试。

所有用例均不访问网络：LLM 相关用例用 Fake 对象或替换 ``_chat_completion``。
"""
from __future__ import annotations

import src.analyzer.sentiment as sentiment_module
from src.analyzer.sentiment import (
    LLMClient,
    SentimentAggregator,
    SentimentEngine,
    SentimentResult,
    SentimentType,
)
from src.contracts import (
    BEARISH,
    BULLISH,
    NEUTRAL,
    STRONG_BEARISH,
    STRONG_BULLISH,
    SentimentScore,
)

import pytest

LONG_BULLISH = (
    "贵州茅台今天放量大涨，主力资金持续净流入，市场情绪明显回暖，"
    "订单饱满，政策支持力度大，估值低估，继续看多后市。"
) * 2

LONG_BEARISH = (
    "公司业绩预亏，商誉减值，监管问询不断，股价连续跌停，主力出货，"
    "散户套牢，流动性危机加剧，市场恐慌踩踏，建议清仓止损。"
) * 2


class _FakeLLM:
    """可配置的离线 LLM 替身。"""

    def __init__(self, result=None, available=True, raises=False):
        self.result = result
        self.available = available
        self.raises = raises
        self.calls = 0
        self.contexts = []

    def is_available(self):
        return self.available

    def analyze_sentiment(self, text, context=None):
        self.calls += 1
        self.contexts.append(context)
        if self.raises:
            raise RuntimeError("fake llm down")
        return self.result


class TestSentimentEngine:
    """默认离线引擎。"""

    def test_default_engine_is_offline(self, monkeypatch):
        monkeypatch.delenv("MINIMAX_API_KEY", raising=False)
        engine = SentimentEngine()
        assert engine.use_llm is False
        result = engine.analyze("今天直接涨停，主升浪来了")
        assert isinstance(result, SentimentScore)
        assert result.engine == "lexicon"
        assert result.score > 0.12
        assert result.label in (BULLISH, STRONG_BULLISH)

    def test_default_engine_never_calls_llm(self):
        fake = _FakeLLM(SentimentResult(SentimentType.BULLISH, 0.9))
        engine = SentimentEngine(use_llm=False, llm=fake)
        engine.analyze(LONG_BEARISH)  # 超过长度阈值也不应调用
        assert fake.calls == 0

    def test_analyze_batch(self):
        engine = SentimentEngine()
        texts = ["今天涨停了", "跌停割肉", "今天天气很好呀"]
        results = engine.analyze_batch(texts)
        assert len(results) == 3
        assert all(isinstance(item, SentimentScore) for item in results)
        assert results[0].score > 0.0
        assert results[1].score < 0.0
        assert results[2].label == NEUTRAL

    def test_lru_cache_returns_same_object(self):
        engine = SentimentEngine()
        first = engine.analyze("利好")
        second = engine.analyze("利好")
        assert first is second

        engine.clear_cache()
        third = engine.analyze("利好")
        assert third is not first
        assert third.score == pytest.approx(first.score)

    def test_batch_reuses_cache(self):
        engine = SentimentEngine()
        results = engine.analyze_batch(["涨停", "涨停", "涨停"])
        assert results[0] is results[1] is results[2]


class TestSentimentEngineWithLLM:
    """可选的 LLM 增强路径。"""

    def test_llm_unavailable_falls_back(self):
        fake = _FakeLLM(available=False)
        engine = SentimentEngine(use_llm=True, llm=fake)
        result = engine.analyze(LONG_BEARISH)
        assert fake.calls == 0
        assert result.engine == "lexicon"
        assert result.score < 0.0

    def test_llm_used_for_long_text(self):
        fake = _FakeLLM(
            SentimentResult(
                SentimentType.BULLISH,
                0.8,
                "资金流入，情绪回暖",
                ["贵州茅台"],
                ["看多", "资金净流入"],
            )
        )
        engine = SentimentEngine(use_llm=True, llm=fake)
        result = engine.analyze(LONG_BULLISH, context="大时代板块")
        assert fake.calls == 1
        assert fake.contexts == ["大时代板块"]
        assert result.engine == "hybrid"
        assert result.score > 0.0
        assert result.label in (BULLISH, STRONG_BULLISH)
        assert result.reasons == ["看多", "资金净流入"]

    def test_llm_skipped_for_short_text(self):
        fake = _FakeLLM(SentimentResult(SentimentType.BULLISH, 0.8))
        engine = SentimentEngine(use_llm=True, llm=fake)
        result = engine.analyze("涨停了")
        assert fake.calls == 0
        assert result.engine == "lexicon"

    def test_llm_exception_falls_back_to_lexicon(self):
        fake = _FakeLLM(SentimentResult(SentimentType.BULLISH, 0.8), raises=True)
        engine = SentimentEngine(use_llm=True, llm=fake)
        result = engine.analyze(LONG_BEARISH)
        assert fake.calls == 1
        assert result.engine == "lexicon"
        assert result.score < 0.0

    def test_llm_failure_result_falls_back_to_lexicon(self):
        # LLMClient 失败时返回 confidence=0 的中性结果
        fake = _FakeLLM(SentimentResult(SentimentType.NEUTRAL, 0.0, "API 失败", [], []))
        engine = SentimentEngine(use_llm=True, llm=fake)
        result = engine.analyze(LONG_BEARISH)
        assert result.engine == "lexicon"
        assert result.score < 0.0


def _offline_client(monkeypatch) -> LLMClient:
    """构造一个不联网、不依赖 openai 的 LLMClient（跳过 __init__）。"""
    client = LLMClient.__new__(LLMClient)
    client.api_key = "unit-test-key"
    client.base_url = "http://127.0.0.1:9/v1"
    client.model = "unit-test-model"
    client.client = object()
    client._init_error = ""
    monkeypatch.setattr(sentiment_module.time, "sleep", lambda *args, **kwargs: None)
    return client


class TestLLMClient:
    """LLM 客户端健壮性（全部离线）。"""

    def test_no_api_key_is_unavailable(self, monkeypatch):
        monkeypatch.delenv("MINIMAX_API_KEY", raising=False)
        client = LLMClient()
        assert client.is_available() is False

        result = client.analyze_sentiment("涨停了")
        assert result.sentiment is SentimentType.NEUTRAL
        assert result.confidence == 0.0
        assert result.mentioned_stocks == []
        assert result.key_points == []

    def test_accepts_base_url_and_model(self, monkeypatch):
        monkeypatch.delenv("MINIMAX_API_KEY", raising=False)
        client = LLMClient(
            api_key="", base_url="http://127.0.0.1:9/v1", model="unit-model"
        )
        assert client.is_available() is False
        assert client.base_url == "http://127.0.0.1:9/v1"
        assert client.model == "unit-model"

    def test_fenced_json_is_parsed(self, monkeypatch):
        client = _offline_client(monkeypatch)
        payload = (
            "```json\n"
            '{"sentiment": "看涨", "confidence": 0.8, "reasoning": "资金流入", '
            '"mentioned_stocks": ["贵州茅台"], "key_points": ["看多"]}\n'
            "```"
        )
        monkeypatch.setattr(client, "_chat_completion", lambda prompt: payload)
        result = client.analyze_sentiment("贵州茅台涨停了")
        assert result.sentiment is SentimentType.BULLISH
        assert result.confidence == pytest.approx(0.8)
        assert result.mentioned_stocks == ["贵州茅台"]
        assert result.key_points == ["看多"]

    def test_json_embedded_in_text_is_parsed(self, monkeypatch):
        client = _offline_client(monkeypatch)
        payload = '分析如下：{"sentiment": "看跌", "confidence": 0.6} 谢谢'
        monkeypatch.setattr(client, "_chat_completion", lambda prompt: payload)
        result = client.analyze_sentiment("跌停")
        assert result.sentiment is SentimentType.BEARISH
        assert result.confidence == pytest.approx(0.6)

    def test_thinking_tags_are_stripped(self, monkeypatch):
        client = _offline_client(monkeypatch)
        payload = (
            "<think>先分析情绪</think>"
            '{"sentiment": "轻度看涨", "confidence": 0.55}'
        )
        monkeypatch.setattr(client, "_chat_completion", lambda prompt: payload)
        result = client.analyze_sentiment("小幅上涨")
        assert result.sentiment is SentimentType.SLIGHTLY_BULLISH

    def test_invalid_json_returns_neutral_after_retries(self, monkeypatch):
        client = _offline_client(monkeypatch)
        calls = {"count": 0}

        def bad_completion(prompt):
            calls["count"] += 1
            return "这不是 JSON"

        monkeypatch.setattr(client, "_chat_completion", bad_completion)
        result = client.analyze_sentiment("跌停")
        assert calls["count"] == 3  # 首次 + 重试 2 次
        assert result.sentiment is SentimentType.NEUTRAL
        assert result.confidence == 0.0

    def test_exception_returns_neutral_after_retries(self, monkeypatch):
        client = _offline_client(monkeypatch)
        calls = {"count": 0}

        def boom(prompt):
            calls["count"] += 1
            raise RuntimeError("network down")

        monkeypatch.setattr(client, "_chat_completion", boom)
        result = client.analyze_sentiment("涨停")
        assert calls["count"] == 3
        assert result.sentiment is SentimentType.NEUTRAL
        assert result.confidence == 0.0


class TestSentimentAggregator:
    """旧版聚合接口字段与边界。"""

    @staticmethod
    def _results():
        return [
            SentimentResult(SentimentType.BULLISH, 0.9, "看多", ["贵州茅台"], ["看多"]),
            SentimentResult(SentimentType.SLIGHTLY_BULLISH, 0.6, "", ["贵州茅台", "比亚迪"], []),
            SentimentResult(SentimentType.NEUTRAL, 0.5, "", [], []),
            SentimentResult(SentimentType.SLIGHTLY_BEARISH, 0.4, "", ["比亚迪"], []),
            SentimentResult(SentimentType.BEARISH, 0.3, "看空", [], []),
        ]

    def test_legacy_fields_present(self):
        report = SentimentAggregator.aggregate(self._results())
        expected_keys = {
            "total_posts",
            "sentiment_distribution",
            "bullish_ratio",
            "bearish_ratio",
            "neutral_ratio",
            "emotion_index",
            "avg_confidence",
            "top_stocks",
            "market_emotion",
        }
        assert expected_keys.issubset(report.keys())
        assert report["total_posts"] == 5
        assert set(report["sentiment_distribution"]) == {
            "strong_bullish",
            "slightly_bullish",
            "neutral",
            "slightly_bearish",
            "strong_bearish",
        }
        assert report["sentiment_distribution"]["strong_bullish"] == 1
        assert report["sentiment_distribution"]["slightly_bullish"] == 1
        assert report["sentiment_distribution"]["neutral"] == 1
        assert report["sentiment_distribution"]["slightly_bearish"] == 1
        assert report["sentiment_distribution"]["strong_bearish"] == 1
        assert report["bullish_ratio"] == pytest.approx(2 / 5)
        assert report["bearish_ratio"] == pytest.approx(2 / 5)
        assert report["neutral_ratio"] == pytest.approx(1 / 5)
        assert report["emotion_index"] == pytest.approx(50.0)
        assert 0.0 <= report["emotion_index"] <= 100.0
        assert report["avg_confidence"] == pytest.approx((0.9 + 0.6 + 0.5 + 0.4 + 0.3) / 5)
        assert report["top_stocks"][0] == ("贵州茅台", 2)
        assert report["market_emotion"] in {"贪婪", "恐惧", "中性"}

    def test_empty_results(self):
        assert SentimentAggregator.aggregate([]) == {"error": "没有分析结果"}

    def test_emotion_index_upper_bound(self):
        results = [SentimentResult(SentimentType.BULLISH, 0.9) for _ in range(8)]
        report = SentimentAggregator.aggregate(results)
        assert report["emotion_index"] == 100.0
        assert report["market_emotion"] == "贪婪"

    def test_emotion_index_lower_bound(self):
        results = [SentimentResult(SentimentType.BEARISH, 0.7) for _ in range(4)]
        report = SentimentAggregator.aggregate(results)
        assert report["emotion_index"] == 0.0
        assert report["market_emotion"] == "恐惧"

    def test_duck_typed_results(self):
        """兼容 test_functional.py 里的 MockResult（只有 sentiment/confidence）。"""

        class _Mock:
            sentiment = SentimentType.BULLISH
            confidence = 0.8
            mentioned_stocks = []

        report = SentimentAggregator.aggregate([_Mock(), _Mock()])
        assert report["total_posts"] == 2
        assert report["emotion_index"] == 100.0

    def test_accepts_contracts_sentiment_score(self):
        scores = [
            SentimentScore(label=STRONG_BULLISH, score=0.8, confidence=0.9),
            SentimentScore(label=STRONG_BEARISH, score=-0.8, confidence=0.7),
        ]
        report = SentimentAggregator.aggregate(scores)  # type: ignore[arg-type]
        assert report["total_posts"] == 2
        assert report["emotion_index"] == pytest.approx(50.0)
