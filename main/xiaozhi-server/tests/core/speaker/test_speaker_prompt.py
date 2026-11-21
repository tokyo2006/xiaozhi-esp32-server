from core.utils.dialogue import Dialogue


def test_speakers_info_asks_for_greeting_once():
    d = Dialogue()
    d.update_system_message("你是小鸭")
    cfg = {"speakers": ["test1,爸爸,程序员，喜欢美式"]}
    msgs = d.get_llm_dialogue_with_memory(None, cfg, "爸爸")
    system = msgs[0]["content"]
    assert "当前说话人：爸爸" in system
    assert "打个招呼" in system
    assert "不要反复叫名字" in system


def test_no_speaker_injection_for_unknown():
    d = Dialogue()
    d.update_system_message("你是小鸭")
    msgs = d.get_llm_dialogue_with_memory(None, {}, "未知说话人")
    assert "<speakers_info>" not in msgs[0]["content"]
