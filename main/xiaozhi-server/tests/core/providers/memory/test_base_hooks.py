from core.providers.memory.base import MemoryProviderBase


class _P(MemoryProviderBase):
    async def save_memory(self, msgs, session_id=None):
        return None

    async def query_memory(self, query):
        return ""


def test_hooks_are_noop_and_bind_sets_identity():
    p = _P({})
    assert p.record_turn([], "s1", "d1", speaker_id="p1") is None
    p.bind_context("d1", "s1", speaker_id="p1")
    assert p.role_id == "d1"
    assert p.session_id == "s1"
    assert p.speaker_id == "p1"
