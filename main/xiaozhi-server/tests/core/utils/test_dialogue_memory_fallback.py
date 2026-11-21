from core.utils.dialogue import Dialogue


def test_memory_is_appended_when_prompt_has_no_tag():
    d = Dialogue()
    d.update_system_message("你是小鸭")
    msgs = d.get_llm_dialogue_with_memory("用户喜欢美式")
    system = msgs[0]["content"]
    assert "<memory>" in system and "用户喜欢美式" in system


def test_memory_replaces_existing_tag():
    d = Dialogue()
    d.update_system_message("你是小鸭<memory>旧</memory>")
    msgs = d.get_llm_dialogue_with_memory("新记忆")
    assert "<memory>\n新记忆\n</memory>" in msgs[0]["content"]
    assert "旧" not in msgs[0]["content"]


def test_memory_backslashes_are_not_reinterpreted():
    d = Dialogue()
    d.update_system_message("你是小鸭<memory>旧</memory>")
    msgs = d.get_llm_dialogue_with_memory(r"用户说 \frac{1}{2} 和 \g<0>")
    system = msgs[0]["content"]
    assert r"\frac{1}{2}" in system
    assert r"\g<0>" in system
    assert "旧" not in system
