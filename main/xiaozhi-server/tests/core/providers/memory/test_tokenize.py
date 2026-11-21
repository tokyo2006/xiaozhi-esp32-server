from core.providers.memory.mem_rag_history.tokenize import (
    index_tokens,
    query_terms,
    fts_match,
    overlap_count,
)


def test_chinese_bigrams_and_unigrams():
    bigrams, unigrams = index_tokens("我喜欢喝美式咖啡")
    for t in ("我喜", "喜欢", "欢喝", "喝美", "美式", "式咖", "咖啡"):
        assert t in bigrams.split()
    assert {"我", "喜", "欢"} <= set(unigrams.split())


def test_ascii_words_are_indexed_lowercase():
    bigrams, _ = index_tokens("我用 iPhone 15 拍照")
    assert "iphone" in bigrams.split()
    assert "15" in bigrams.split()


def test_punctuation_only_is_empty():
    assert index_tokens("，。！？ ") == ("", "")


def test_query_terms_capped():
    assert len(query_terms("我们今天去苏州看金毛豆豆顺便喝美式咖啡")) <= 24


def test_fts_match_quotes_terms():
    assert fts_match(["喜欢", "美式"]) == '"喜欢" OR "美式"'


def test_overlap_count():
    assert overlap_count(["喜欢", "美式"], "我 喜欢 美式 咖啡") == 2
    assert overlap_count(["喜欢"], "今天 天气") == 0
