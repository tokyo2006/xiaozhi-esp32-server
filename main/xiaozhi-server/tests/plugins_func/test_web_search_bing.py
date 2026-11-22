from plugins_func.functions.web_search import _parse_bing_html

HTML = """
<ol id="b_results">
  <li class="b_algo"><h2><a href="https://example.com/a">苏州天气预报</a></h2>
    <div class="b_caption"><p>苏州今天晴，14 度。</p></div></li>
  <li class="b_algo"><h2><a href="https://example.com/b">苏州旅游</a></h2>
    <div class="b_caption"><p>园林和古城。</p></div></li>
</ol>
"""


def test_parse_bing_results():
    text = _parse_bing_html(HTML, 2)
    assert "苏州天气预报" in text and "14 度" in text
    assert "https://example.com/a" in text


def test_parse_bing_empty():
    assert "未找到" in _parse_bing_html("<html></html>", 3)
