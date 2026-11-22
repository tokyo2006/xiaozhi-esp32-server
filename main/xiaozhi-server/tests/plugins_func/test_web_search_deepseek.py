from plugins_func.functions.web_search import (
    _deepseek_key_from_llm,
    _format_deepseek_results,
)

DATA = {
    "results": [
        {
            "rerank_score": 1.9,
            "title": "苏州天气",
            "summary": "苏州今天多云，18 度。",
            "snippet": "短摘要",
            "url": "https://example.com/a",
            "site_name": "中国天气网",
            "date": "2026-11-22T00:00:00+00:00",
        },
        {"title": "", "summary": "无标题应被跳过"},
        {
            "rerank_score": 1.2,
            "title": "苏州旅游",
            "summary": "园林",
            "site_name": None,
            "date": None,
        },
    ]
}


def test_format_skips_empty_titles_and_truncates():
    text = _format_deepseek_results(DATA, 5)
    assert "苏州天气" in text and "苏州旅游" in text
    assert "无标题应被跳过" not in text
    assert "来源：中国天气网 · 2026-11-22" in text
    assert text.count("标题：") == 2


def test_format_respects_max_results():
    text = _format_deepseek_results(DATA, 1)
    assert "苏州天气" in text and "苏州旅游" not in text


def test_format_empty():
    assert "未找到" in _format_deepseek_results({"results": []}, 3)


def test_key_reuse_from_llm_only_for_deepseek():
    cfg = {
        "selected_module": {"LLM": "DeepSeekLLM"},
        "LLM": {"DeepSeekLLM": {"url": "https://api.deepseek.com", "api_key": "sk-x"}},
    }
    assert _deepseek_key_from_llm(cfg) == "sk-x"
    cfg["LLM"]["DeepSeekLLM"]["url"] = "https://api.openai.com/v1"
    assert _deepseek_key_from_llm(cfg) == ""
