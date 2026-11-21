import asyncio
import time
import aiohttp
import requests
from urllib.parse import urlparse, parse_qs
from typing import Optional, Dict, NamedTuple
from config.logger import setup_logging
from core.utils.cache.manager import cache_manager
from core.utils.cache.config import CacheType

TAG = __name__
logger = setup_logging()

# 未命中声纹时沿用的展示名。下游只把这个名字交给 LLM，不把它当成真实身份。
UNKNOWN_SPEAKER_NAME = "未知说话人"


class SpeakerIdentification(NamedTuple):
    """一次声纹识别结果。speaker_id 仅在命中已配置说话人时有值。"""

    speaker_id: Optional[str]
    name: str


def resolve_speaker_identification(
    speaker_id: Optional[str],
    score: float,
    speaker_map: Dict[str, Dict[str, str]],
    similarity_threshold: float,
) -> SpeakerIdentification:
    """把声纹接口返回的 speaker_id / score 解析成展示名，并保留命中的 id。"""
    if score < similarity_threshold:
        return SpeakerIdentification(None, UNKNOWN_SPEAKER_NAME)
    if speaker_id and speaker_id in speaker_map:
        return SpeakerIdentification(speaker_id, speaker_map[speaker_id]["name"])
    return SpeakerIdentification(None, UNKNOWN_SPEAKER_NAME)


class VoiceprintProvider:
    """声纹识别服务提供者"""
    
    def __init__(self, config: dict):
        self.original_url = config.get("url", "")
        self.speakers = config.get("speakers", [])
        self.speaker_map = self._parse_speakers()
        # 声纹识别相似度阈值，默认0.4
        self.similarity_threshold = float(config.get("similarity_threshold", 0.4))
        
        # 解析API地址和密钥
        self.api_url = None
        self.api_key = None
        self.speaker_ids = []
        
        if not self.original_url:
            logger.bind(tag=TAG).warning("声纹识别URL未配置，声纹识别将被禁用")
            self.enabled = False
        else:
            # 解析URL和key
            parsed_url = urlparse(self.original_url)
            base_url = f"{parsed_url.scheme}://{parsed_url.netloc}"
            
            # 从查询参数中提取key
            query_params = parse_qs(parsed_url.query)
            self.api_key = query_params.get('key', [''])[0]
            
            if not self.api_key:
                logger.bind(tag=TAG).error("URL中未找到key参数，声纹识别将被禁用")
                self.enabled = False
            else:
                # 构造identify接口地址
                self.api_url = f"{base_url}/voiceprint/identify"
                
                # 提取speaker_ids
                for speaker_str in self.speakers:
                    try:
                        parts = speaker_str.split(",", 2)
                        if len(parts) >= 1:
                            speaker_id = parts[0].strip()
                            self.speaker_ids.append(speaker_id)
                    except Exception:
                        continue
                
                # 检查是否有有效的说话人配置
                if not self.speaker_ids:
                    logger.bind(tag=TAG).warning("未配置有效的说话人，声纹识别将被禁用")
                    self.enabled = False
                else:
                    # 进行健康检查，验证服务器是否可用
                    if self._check_server_health():
                        self.enabled = True
                        logger.bind(tag=TAG).info(f"声纹识别已启用: API={self.api_url}, 说话人={len(self.speaker_ids)}个, 相似度阈值={self.similarity_threshold}")
                    else:
                        self.enabled = False
                        logger.bind(tag=TAG).warning(f"声纹识别服务器不可用，声纹识别已禁用: {self.api_url}")
    
    def _parse_speakers(self) -> Dict[str, Dict[str, str]]:
        """解析说话人配置"""
        speaker_map = {}
        for speaker_str in self.speakers:
            try:
                parts = speaker_str.split(",", 2)
                if len(parts) >= 3:
                    speaker_id, name, description = parts[0].strip(), parts[1].strip(), parts[2].strip()
                    speaker_map[speaker_id] = {
                        "name": name,
                        "description": description
                    }
            except Exception as e:
                logger.bind(tag=TAG).warning(f"解析说话人配置失败: {speaker_str}, 错误: {e}")
        return speaker_map
    
    def _check_server_health(self) -> bool:
        """检查声纹识别服务器健康状态"""
        if not self.api_url or not self.api_key:
            return False
    
        cache_key = f"{self.api_url}:{self.api_key}"
        
        # 检查缓存
        cached_result = cache_manager.get(CacheType.VOICEPRINT_HEALTH, cache_key)
        if cached_result is not None:
            logger.bind(tag=TAG).debug(f"使用缓存的健康状态: {cached_result}")
            return cached_result
        
        # 缓存过期或不存在
        logger.bind(tag=TAG).info("执行声纹服务器健康检查")
        
        try:
            # 健康检查URL
            parsed_url = urlparse(self.api_url)
            health_url = f"{parsed_url.scheme}://{parsed_url.netloc}/voiceprint/health?key={self.api_key}"
            
            # 发送健康检查请求
            response = requests.get(health_url, timeout=3)
            
            if response.status_code == 200:
                result = response.json()
                if result.get("status") == "healthy":
                    logger.bind(tag=TAG).info("声纹识别服务器健康检查通过")
                    is_healthy = True
                else:
                    logger.bind(tag=TAG).warning(f"声纹识别服务器状态异常: {result}")
                    is_healthy = False
            else:
                logger.bind(tag=TAG).warning(f"声纹识别服务器健康检查失败: HTTP {response.status_code}")
                is_healthy = False
                
        except requests.exceptions.ConnectTimeout:
            logger.bind(tag=TAG).warning("声纹识别服务器连接超时")
            is_healthy = False
        except requests.exceptions.ConnectionError:
            logger.bind(tag=TAG).warning("声纹识别服务器连接被拒绝")
            is_healthy = False
        except Exception as e:
            logger.bind(tag=TAG).warning(f"声纹识别服务器健康检查异常: {e}")
            is_healthy = False
        
        # 使用全局缓存管理器缓存结果
        cache_manager.set(CacheType.VOICEPRINT_HEALTH, cache_key, is_healthy)
        logger.bind(tag=TAG).info(f"健康检查结果已缓存: {is_healthy}")
        
        return is_healthy
    
    async def identify_speaker(self, audio_data: bytes, session_id: str) -> Optional[str]:
        """识别说话人，返回展示名。需要 speaker_id 时用 identify_speaker_detail。"""
        identified = await self.identify_speaker_detail(audio_data, session_id)
        if identified is None:
            return None
        return identified.name

    async def identify_speaker_detail(
        self, audio_data: bytes, session_id: str
    ) -> Optional[SpeakerIdentification]:
        """识别说话人，同时返回声纹 id 和展示名。"""
        if not self.enabled or not self.api_url or not self.api_key:
            logger.bind(tag=TAG).debug("声纹识别功能已禁用或未配置，跳过识别")
            return None
            
        try:
            api_start_time = time.monotonic()
            
            # 准备请求头
            headers = {
                'Authorization': f'Bearer {self.api_key}',
                'Accept': 'application/json'
            }
            
            # 准备multipart/form-data数据
            data = aiohttp.FormData()
            data.add_field('speaker_ids', ','.join(self.speaker_ids))
            data.add_field('file', audio_data, filename='audio.wav', content_type='audio/wav')
            
            timeout = aiohttp.ClientTimeout(total=10)
            
            # 网络请求
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self.api_url, headers=headers, data=data) as response:
                    
                    if response.status == 200:
                        result = await response.json()
                        speaker_id = result.get("speaker_id")
                        score = result.get("score", 0)
                        total_elapsed_time = time.monotonic() - api_start_time
                        
                        logger.bind(tag=TAG).info(f"声纹识别耗时: {total_elapsed_time:.3f}s")
                        
                        identified = resolve_speaker_identification(
                            speaker_id, score, self.speaker_map, self.similarity_threshold
                        )
                        # 三种结果：命中 / 低于阈值 / id不在配置中
                        if identified.speaker_id:
                            logger.bind(tag=TAG).info(
                                f"声纹识别成功: {identified.name} (id: {identified.speaker_id}, 相似度: {score:.3f})"
                            )
                        elif score < self.similarity_threshold:
                            logger.bind(tag=TAG).warning(f"声纹识别相似度{score:.3f}低于阈值{self.similarity_threshold}")
                        else:
                            logger.bind(tag=TAG).warning(f"未识别的说话人ID: {speaker_id}")
                        return identified
                    else:
                        logger.bind(tag=TAG).error(f"声纹识别API错误: HTTP {response.status}")
                        return None
                        
        except asyncio.TimeoutError:
            elapsed = time.monotonic() - api_start_time
            logger.bind(tag=TAG).error(f"声纹识别超时: {elapsed:.3f}s")
            return None
        except Exception as e:
            elapsed = time.monotonic() - api_start_time
            logger.bind(tag=TAG).error(f"声纹识别失败: {e}")
            return None



class LocalVoiceprintProvider:
    """进程内 CAM++ 声纹识别，不依赖外部 HTTP 服务。"""

    def __init__(self, config, role_id=None, embedder=None, store=None):
        import os

        from core.speaker.embedder import get_embedder, resolve_model_path
        from core.speaker.store import SpeakerStore
        from config.config_loader import get_project_dir

        config = config or {}
        self.config = config
        self.role_id = role_id
        self.threshold = float(config.get("similarity_threshold", 0.6))
        self.min_audio_seconds = float(config.get("min_audio_seconds", 1.2))
        self._embedder = embedder or get_embedder(
            resolve_model_path(config.get("model_path") or "")
        )
        db_path = config.get("db_path") or "data/chat_memory.db"
        if not os.path.isabs(db_path):
            db_path = os.path.join(get_project_dir(), db_path)
        self._store = store or SpeakerStore(db_path)
        self.enabled = bool(getattr(self._embedder, "available", False))

    def people_for_prompt(self) -> list[str]:
        """把已登记人物转成 speakers_info 需要的 "id,称呼,描述" 列表。"""
        try:
            return [
                f"{row['id']},{row['name']},{row.get('description') or ''}"
                for row in self._store.list_people()
            ]
        except Exception:
            return []

    async def identify_speaker_detail(self, audio_data: bytes, session_id: str):
        from core.speaker.embedder import load_wav

        if not self.enabled or not audio_data:
            return None
        if load_wav(audio_data, self.min_audio_seconds) is None:
            return None
        started = time.monotonic()
        vec = self._embedder.embed_wav(audio_data)
        if vec is None:
            return None
        if self.role_id:
            try:
                token = self._store.peek_pending_token(self.role_id)
                enrolled = self._store.consume_pending(self.role_id, vec)
                if enrolled and token:
                    # 原声只进内存缓存，供页面录完立即回放，不落盘
                    from core.speaker import enroll_audio

                    enroll_audio.put(token, audio_data, enrolled)
            except Exception as exc:
                logger.bind(tag=TAG).warning(f"写入鸭子录入样本失败: {exc}")
        person_id, name, score = self._store.match(vec, self.threshold)
        logger.bind(tag=TAG).info(
            f"本地声纹: id={person_id} score={score:.3f} "
            f"elapsed_ms={(time.monotonic() - started) * 1000:.1f}"
        )
        if person_id:
            return SpeakerIdentification(person_id, name)
        # 未命中返回 None：否则 "未知说话人" 会被 json 进用户消息，模型会喊这个称呼
        return None


def build_voiceprint_provider(config, role_id=None):
    """有 model_path 走本地 CAM++；否则沿用外部声纹服务。"""
    if (config or {}).get("model_path"):
        return LocalVoiceprintProvider(config, role_id=role_id)
    return VoiceprintProvider(config)
