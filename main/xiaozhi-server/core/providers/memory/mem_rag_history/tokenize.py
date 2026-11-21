"""中文/英文轻量分词，供 SQLite FTS5 使用。

不引入 jieba 等词典依赖：中文连续段生成单字 + 相邻二字，英文/数字按词切。
二字组负责精度（"豆豆""美式"），单字列以低权重补召回。
"""

import unicodedata

_CJK_START = "\u4e00"
_CJK_END = "\u9fff"


def _is_cjk(ch: str) -> bool:
    return _CJK_START <= ch <= _CJK_END


def _is_word(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("0" <= ch <= "9") or ch == "_"


def _dedupe(items):
    seen = set()
    out = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def index_tokens(text: str) -> tuple[str, str]:
    """返回 ``(bigrams, unigrams)`` 两列，空格分隔。"""
    if not text:
        return "", ""
    text = unicodedata.normalize("NFKC", text).lower()

    bigrams = []
    unigrams = []
    run = ""

    def flush_cjk():
        nonlocal run
        if not run:
            return
        unigrams.extend(run)
        bigrams.extend(run[i:i + 2] for i in range(len(run) - 1))
        run = ""

    word = ""

    def flush_word():
        nonlocal word
        if word:
            bigrams.append(word)
            word = ""

    for ch in text:
        if _is_cjk(ch):
            flush_word()
            run += ch
            continue
        flush_cjk()
        if _is_word(ch):
            word += ch
        else:
            flush_word()

    flush_cjk()
    flush_word()

    return " ".join(_dedupe(bigrams)), " ".join(_dedupe(unigrams))


def query_terms(text: str, limit: int = 24) -> list[str]:
    """把查询词转成用于 FTS MATCH 的词列表。"""
    bigrams, _ = index_tokens(text)
    return bigrams.split()[:limit]


def fts_match(terms: list[str]) -> str:
    """构造安全的 FTS5 MATCH 表达式；词内引号会被去掉。"""
    cleaned = [t.replace('"', "") for t in terms if t.replace('"', "")]
    if not cleaned:
        return ""
    return " OR ".join(f'"{t}"' for t in cleaned)


def overlap_count(terms: list[str], doc_bigrams: str) -> int:
    """查询词与文档二字组的重合数量，用于过滤弱匹配。"""
    if not terms or not doc_bigrams:
        return 0
    return len(set(terms) & set(doc_bigrams.split()))
