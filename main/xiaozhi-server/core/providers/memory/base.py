from abc import ABC, abstractmethod
from config.logger import setup_logging

TAG = __name__
logger = setup_logging()


class MemoryProviderBase(ABC):
    def __init__(self, config):
        self.config = config
        self.role_id = None
        self.session_id = None
        self.speaker_id = None

    def set_llm(self, llm):
        self.llm = llm

    def bind_context(self, role_id, session_id=None, speaker_id=None):
        """Handler 共享 provider 时，每次调用前绑定本轮身份。"""
        self.role_id = role_id
        self.session_id = session_id
        self.speaker_id = speaker_id

    def record_turn(self, msgs, session_id=None, role_id=None, speaker_id=None):
        """可选钩子：一轮对话完成后归档。默认不记录。"""
        return None

    @abstractmethod
    async def save_memory(self, msgs, session_id=None):
        """Save a new memory for specific role and return memory ID"""
        print("this is base func", msgs)

    @abstractmethod
    async def query_memory(self, query: str) -> str:
        """Query memories for specific role based on similarity"""
        return "please implement query method"

    def init_memory(self, role_id, llm, **kwargs):
        self.role_id = role_id
        self.llm = llm
