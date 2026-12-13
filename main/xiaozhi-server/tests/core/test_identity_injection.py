"""身份类问题必须重新注入说话人，否则模型只能靠历史猜。"""
from core.connection import wants_identity


def test_identity_questions_are_detected():
    for q in ("你听不见我是谁吗？", "你知道我是谁吗", "你认得我吗",
              "还记得我是谁", "猜猜我是谁", "听得出我是谁吗"):
        assert wants_identity(q), q


def test_ordinary_questions_are_not_identity_questions():
    for q in ("今天天气怎么样", "提醒我八点喝水", "做个开心的表情", ""):
        assert not wants_identity(q), q


def test_none_is_safe():
    assert not wants_identity(None)
