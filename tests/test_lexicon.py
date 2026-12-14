"""离线财经词典引擎单元测试（不访问网络）。"""
from __future__ import annotations

import time

import pytest

from src.analyzer.lexicon import (
    BEARISH_WORDS,
    BULLISH_WORDS,
    INTENSIFIERS,
    NEGATORS,
    RISK_WORDS,
    WEAKENERS,
    clean_nga_text,
    score_text,
    split_sentences,
)
from src.contracts import (
    BEARISH,
    BULLISH,
    NEUTRAL,
    STRONG_BEARISH,
    STRONG_BULLISH,
    SentimentScore,
)


class TestBullish:
    """看多文本打分。"""

    def test_strong_bullish_sentence(self):
        result = score_text("今天直接涨停，主升浪来了，满仓干！")
        assert isinstance(result, SentimentScore)
        assert result.score > 0.5
        assert result.label == STRONG_BULLISH
        assert result.bullish_hits >= 2
        assert result.bearish_hits == 0
        assert result.engine == "lexicon"
        assert 0.15 <= result.confidence <= 0.95
        assert any("涨停" in reason for reason in result.reasons)

    def test_required_bullish_words_are_scored(self):
        for word in ("涨停", "牛回速归", "国产替代", "困境反转", "一字板", "抢筹", "净流入"):
            assert word in BULLISH_WORDS
            assert score_text(word).score > 0.0

    def test_reason_format(self):
        result = score_text("涨停")
        assert result.reasons == ["涨停(+)"]
        assert result.bullish_hits == 1


class TestBearish:
    """看空文本打分。"""

    def test_strong_bearish_sentence(self):
        result = score_text("开盘就跌停，主力砸盘，赶紧割肉跑路！")
        assert result.score < -0.5
        assert result.label == STRONG_BEARISH
        assert result.bearish_hits >= 2
        assert result.bullish_hits == 0
        assert result.engine == "lexicon"
        assert any("跌停" in reason for reason in result.reasons)

    def test_required_bearish_words_are_scored(self):
        for word in ("跌停", "核按钮", "商誉减值", "立案调查", "流动性危机", "踩踏", "退市"):
            assert word in BEARISH_WORDS
            assert score_text(word).score < 0.0

    def test_reason_format(self):
        result = score_text("套牢")
        assert result.reasons == ["套牢(-)"]
        assert result.bearish_hits == 1


class TestNegation:
    """否定词处理：翻转符号并降权。"""

    def test_do_not_bottom_fish_is_negative(self):
        result = score_text("不要抄底")
        assert result.score < 0.0
        assert result.label in (BEARISH, STRONG_BEARISH)
        assert result.bullish_hits == 0
        assert result.bearish_hits == 1

    def test_no_limit_down_is_not_bearish(self):
        result = score_text("没有跌停")
        assert result.score > -0.12
        assert result.label not in (BEARISH, STRONG_BEARISH)
        assert result.bearish_hits == 0

    def test_negator_requires_required_words(self):
        for word in ("不", "没", "没有", "别", "勿", "莫", "并非", "不是", "难以", "无法", "尚未"):
            assert word in NEGATORS


class TestIntensity:
    """程度词放大 / 弱化词缩小。"""

    def test_intensity_and_weakening_ordering(self):
        plain = score_text("利好")
        strong = score_text("非常利好")
        weak = score_text("稍微利好")
        assert strong.score > plain.score > weak.score
        assert strong.score > 0.6
        assert 0.0 < weak.score < 0.35

    def test_bearish_intensity(self):
        assert score_text("极度恐慌").score < score_text("恐慌").score < 0.0

    def test_required_modifier_words(self):
        for word in ("极度", "超级", "非常", "特别", "严重", "疯狂", "彻底", "史诗级"):
            assert word in INTENSIFIERS
        for word in ("有点", "稍微", "小幅", "略微", "可能", "也许", "或许", "感觉"):
            assert word in WEAKENERS


class TestRhetorical:
    """反问 / 反讽：含看多词的问号句不能直接判为看多。"""

    def test_question_with_bullish_word_not_bullish(self):
        result = score_text("还能涨吗？")
        assert result.score < 0.12
        assert result.label not in (BULLISH, STRONG_BULLISH)

    def test_sarcastic_question_turns_bearish(self):
        result = score_text("这也叫利好？")
        assert result.score < 0.0
        assert result.label in (BEARISH, STRONG_BEARISH)


class TestEdgeCases:
    """空文本、NGA 标签、混合多空。"""

    def test_empty_and_whitespace_text(self):
        for text in ("", "   ", "\n\t"):
            result = score_text(text)
            assert result.score == 0.0
            assert result.label == NEUTRAL
            assert result.confidence <= 0.2
            assert result.reasons == []
            assert result.engine == "lexicon"
        assert score_text(None).score == 0.0  # type: ignore[arg-type]

    def test_low_confidence_without_hits(self):
        result = score_text("今天天气很好呀")
        assert result.bullish_hits == 0
        assert result.bearish_hits == 0
        assert result.confidence == pytest.approx(0.15)
        assert result.label == NEUTRAL

    def test_nga_bbcode_cleaned(self):
        text = (
            "[quote]昨天涨停了，满仓[/quote][b]今天[/b]"
            "[s:ac:哭]彻底崩盘[/s:ac:哭][tid=123456]原帖[/tid]"
        )
        result = score_text(text)
        assert result.score < -0.3
        assert result.label in (BEARISH, STRONG_BEARISH)
        assert result.bullish_hits == 0
        assert not any("涨停" in reason for reason in result.reasons)

    def test_clean_nga_text_keeps_chinese_body(self):
        assert clean_nga_text("[b]涨停[/b]") == "涨停"
        assert clean_nga_text("[quote]引用内容[/quote]正文") == "正文"

    def test_mixed_signals(self):
        result = score_text("利好但风险也大，谨慎点")
        assert result.bullish_hits >= 1
        assert result.bearish_hits >= 1
        assert -0.45 < result.score < 0.45
        assert 0.15 <= result.confidence <= 0.95

    def test_conflicting_signals_are_cancelled(self):
        result = score_text("涨停跌停")
        assert result.score == pytest.approx(0.0, abs=1e-6)
        assert result.label == NEUTRAL

    def test_risk_words_recognized(self):
        assert "风险" in RISK_WORDS
        assert score_text("注意风险").score < 0.0


class TestSplitSentences:
    """切句行为。"""

    def test_chinese_punctuation(self):
        assert split_sentences("第一句。第二句！第三句？第四句；第五句\n第六句") == [
            "第一句",
            "第二句",
            "第三句",
            "第四句",
            "第五句",
            "第六句",
        ]

    def test_english_punctuation(self):
        assert split_sentences("up. down! why? ok; done") == [
            "up",
            "down",
            "why",
            "ok",
            "done",
        ]

    def test_empty_sentences_filtered(self):
        assert split_sentences("。。\n  ") == []
        assert split_sentences("") == []
        assert split_sentences("   ") == []

    def test_nga_tags_preserved(self):
        assert split_sentences("[b]涨停[/b]。跌停") == ["[b]涨停[/b]", "跌停"]


class TestPerformance:
    """性能 smoke：1000 字文本 < 0.05s（验收线 20ms，测试留余量）。"""

    def test_1000_chars_under_50ms(self):
        base = (
            "今天涨停了，主力资金净流入，明天继续看多。"
            "套牢的兄弟们别慌，不要割肉，等待反弹。"
        )
        text = base * 30
        assert len(text) > 1000

        score_text(text)  # 预热
        started = time.perf_counter()
        result = score_text(text)
        elapsed = time.perf_counter() - started

        assert elapsed < 0.05
        assert result.bullish_hits > 0
        assert isinstance(result.score, float)
