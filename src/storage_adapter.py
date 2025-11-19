"""
存储适配器，提供统一的接口来处理Redis、MongoDB和本地文件存储。
根据配置自动选择存储后端，优先级：Redis > MongoDB > 本地文件。
"""
import asyncio
import os
import json
from typing import Dict, Any, List, Optional, Protocol

from log import log


class StorageBackend(Protocol):
    """存储后端协议"""
    
    async def initialize(self) -> None:
        """初始化存储后端"""
        ...
    
    async def close(self) -> None:
        """关闭存储后端"""
        ...
    
    # 凭证管理
    async def store_credential(self, filename: str, credential_data: Dict[str, Any]) -> bool:
        """存储凭证数据"""
        ...
    
    async def get_credential(self, filename: str) -> Optional[Dict[str, Any]]:
        """获取凭证数据"""
        ...
    
    async def list_credentials(self) -> List[str]:
        """列出所有凭证文件名"""
        ...
    
    async def delete_credential(self, filename: str) -> bool:
        """删除凭证"""
        ...
    
    # 状态管理
    async def update_credential_state(self, filename: str, state_updates: Dict[str, Any]) -> bool:
        """更新凭证状态"""
        ...
    
    async def get_credential_state(self, filename: str) -> Dict[str, Any]:
        """获取凭证状态"""
        ...
    
    async def get_all_credential_states(self) -> Dict[str, Dict[str, Any]]:
        """获取所有凭证状态"""
        ...
    
    # 配置管理
    async def set_config(self, key: str, value: Any) -> bool:
        """设置配置项"""
        ...
    
    async def get_config(self, key: str, default: Any = None) -> Any:
        """获取配置项"""
        ...
    
    async def get_all_config(self) -> Dict[str, Any]:
        """获取所有配置"""
        ...
    
    async def delete_config(self, key: str) -> bool:
        """删除配置项"""
        ...
    
    # 使用统计管理
    async def update_usage_stats(self, filename: str, stats_updates: Dict[str, Any]) -> bool:
        """更新使用统计"""
        ...
    
    async def get_usage_stats(self, filename: str) -> Dict[str, Any]:
        """获取使用统计"""
        ...
    
    async def get_all_usage_stats(self) -> Dict[str, Dict[str, Any]]:
        """获取所有使用统计"""
        ...




class StorageAdapter:
    """存储适配器，根据配置选择存储后端"""
    
    def __init__(self):
        self._backend: Optional["StorageBackend"] = None
        self._initialized = False
        self._lock = asyncio.Lock()
    
    async def initialize(self) -> None:
        """初始化存储适配器"""
        async with self._lock:
            if self._initialized:
                return

            # 按优先级检查存储后端：Redis > Postgres > MongoDB > 本地文件
            redis_uri = os.getenv("REDIS_URI", "")
            mongodb_uri = os.getenv("MONGODB_URI", "")

            # 优先尝试Redis存储（增加重试机制）
            if redis_uri:
                max_retries = 3
                retry_delay = 1.0

                for attempt in range(max_retries):
                    try:
                        from .storage.redis_manager import RedisManager
                        self._backend = RedisManager()
                        await self._backend.initialize()
                        log.info(f"Using Redis storage backend (connected on attempt {attempt + 1})")
                        break  # 成功连接，跳出重试循环
                    except ImportError as e:
                        log.error(f"Failed to import Redis backend: {e}")
                        log.info("Falling back to next available storage backend")
                        self._backend = None
                        break  # Import错误不重试
                    except Exception as e:
                        log.error(f"Failed to initialize Redis backend (attempt {attempt + 1}/{max_retries}): {e}")
                        self._backend = None

                        if attempt < max_retries - 1:
                            log.info(f"Retrying Redis connection in {retry_delay} seconds...")
                            await asyncio.sleep(retry_delay)
                            retry_delay *= 2  # 指数退避
                        else:
                            log.warning("Redis connection failed after all retries, falling back to next storage backend")
                            break
            
            # 如果Redis不可用或未配置，接下来尝试Postgres（优先级低于Redis）
            postgres_dsn = os.getenv("POSTGRES_DSN", "")
            if not self._backend and postgres_dsn:
                try:
                    from .storage.postgres_manager import PostgresManager
                    self._backend = PostgresManager()
                    await self._backend.initialize()
                    log.info("Using Postgres storage backend")
                except ImportError as e:
                    log.error(f"Failed to import Postgres backend: {e}")
                    log.info("Falling back to next available storage backend")
                except Exception as e:
                    log.error(f"Failed to initialize Postgres backend: {e}")
                    log.info("Falling back to next available storage backend")

            # 如果Redis和Postgres不可用，尝试MongoDB存储
            if not self._backend and mongodb_uri:
                try:
                    from .storage.mongodb_manager import MongoDBManager
                    self._backend = MongoDBManager()
                    await self._backend.initialize()
                    log.info("Using MongoDB storage backend")
                except ImportError as e:
                    log.error(f"Failed to import MongoDB backend: {e}")
                    log.info("Falling back to file storage backend")
                except Exception as e:
                    log.error(f"Failed to initialize MongoDB backend: {e}")
                    log.info("Falling back to file storage backend")
            
            # 如果Redis和MongoDB都不可用，使用文件存储
            if not self._backend:
                from .storage.file_storage_manager import FileStorageManager
                self._backend = FileStorageManager()
                await self._backend.initialize()
                log.info("Using file storage backend")
            
            self._initialized = True
    
    async def close(self) -> None:
        """关闭存储适配器"""
        if self._backend:
            await self._backend.close()
            self._backend = None
            self._initialized = False
    
    def _ensure_initialized(self):
        """确保存储适配器已初始化"""
        if not self._initialized or not self._backend:
            raise RuntimeError("Storage adapter not initialized")
    
    # ============ 凭证管理 ============
    
    async def store_credential(self, filename: str, credential_data: Dict[str, Any]) -> bool:
        """
        存储凭证数据 - 先保存到文件系统（主存储），再缓存到 Redis
        这样确保凭证永久保存，Redis 只是缓存层
        """
        self._ensure_initialized()

        # ===== 步骤1: 先保存到文件系统（主存储，永久保存）=====
        try:
            import os
            import json

            # 优先使用环境变量CREDENTIALS_DIR，如果未设置则使用挂载点的绝对路径
            # 这样确保在Docker容器中也能正确保存到挂载卷
            creds_dir = os.getenv("CREDENTIALS_DIR")
            if not creds_dir:
                # Docker容器中的挂载点路径
                creds_dir = "/www/wwwroot/gcli2api/creds"
                # 如果路径不存在，尝试使用相对路径（本地开发环境）
                if not os.path.exists(creds_dir):
                    creds_dir = "./creds"

            os.makedirs(creds_dir, exist_ok=True)

            # 保存到文件
            file_path = os.path.join(creds_dir, filename)
            with open(file_path, 'w', encoding='utf-8') as f:
                json.dump(credential_data, f, ensure_ascii=False, indent=2)

            log.info(f"✅ 凭证已保存到文件（主存储）: {file_path}")

        except Exception as e:
            # 文件保存失败，整个操作失败
            log.error(f"❌ 保存凭证到文件失败: {filename} - {e}")
            return False

        # ===== 步骤2: 然后缓存到 Redis/MongoDB（缓存层，提高性能）=====
        try:
            success = await self._backend.store_credential(filename, credential_data)
            if success:
                log.debug(f"凭证已缓存到 {self._backend.__class__.__name__}: {filename}")
            else:
                # Redis 缓存失败不影响整体，因为文件已保存
                log.warning(f"缓存凭证到 {self._backend.__class__.__name__} 失败（不影响使用，文件已保存）: {filename}")
        except Exception as e:
            # Redis 出错不影响整体
            log.warning(f"缓存凭证时出错（不影响使用，文件已保存）: {filename} - {e}")

        # 只要文件保存成功就返回 True
        return True
    
    async def get_credential(self, filename: str) -> Optional[Dict[str, Any]]:
        """
        获取凭证数据 - 优先从 Redis 缓存读取（快），缓存未命中则从文件读取（主存储）
        自动将文件中的数据回写到缓存
        """
        self._ensure_initialized()

        # ===== 步骤1: 先尝试从 Redis 缓存读取（快速）=====
        cred_data = None
        try:
            cred_data = await self._backend.get_credential(filename)
            if cred_data:
                log.debug(f"从缓存命中凭证: {filename}")
                return cred_data
        except Exception as e:
            log.debug(f"从缓存读取失败，将从文件读取: {filename} - {e}")

        # ===== 步骤2: 缓存未命中，从文件系统读取（主存储）=====
        try:
            import os
            import json

            # 使用与 store_credential 相同的路径逻辑
            creds_dir = os.getenv("CREDENTIALS_DIR")
            if not creds_dir:
                creds_dir = "/www/wwwroot/gcli2api/creds"
                if not os.path.exists(creds_dir):
                    creds_dir = "./creds"

            file_path = os.path.join(creds_dir, filename)

            if os.path.exists(file_path):
                with open(file_path, 'r', encoding='utf-8') as f:
                    cred_data = json.load(f)

                if cred_data:
                    log.info(f"从文件读取凭证（缓存未命中）: {filename}")

                    # ===== 步骤3: 自动回写到 Redis 缓存（提高后续读取性能）=====
                    try:
                        await self._backend.store_credential(filename, cred_data)
                        log.debug(f"已将凭证回写到缓存: {filename}")
                    except Exception as e:
                        # 回写缓存失败不影响返回数据
                        log.debug(f"回写缓存失败（不影响使用）: {filename} - {e}")

                    return cred_data

        except Exception as e:
            log.error(f"从文件读取凭证失败: {filename} - {e}")

        return None
    
    async def list_credentials(self) -> List[str]:
        """
        列出所有凭证文件名 - 以文件系统为准（主存储），Redis 为辅（缓存）
        确保文件系统是单一真实来源（Single Source of Truth）
        """
        self._ensure_initialized()

        all_creds = set()

        # ===== 步骤1: 从文件系统获取凭证列表（主存储，权威来源）=====
        try:
            import os

            # 使用与 store_credential 相同的路径逻辑
            creds_dir = os.getenv("CREDENTIALS_DIR")
            if not creds_dir:
                creds_dir = "/www/wwwroot/gcli2api/creds"
                if not os.path.exists(creds_dir):
                    creds_dir = "./creds"

            if os.path.exists(creds_dir):
                file_creds = [f for f in os.listdir(creds_dir) if f.endswith('.json')]
                all_creds.update(file_creds)
                log.debug(f"从文件系统发现 {len(file_creds)} 个凭证")
            else:
                log.warning(f"凭证目录不存在: {creds_dir}")

        except Exception as e:
            log.error(f"读取文件系统凭证列表失败: {e}")

        # ===== 步骤2: 检查并清理仅存在于缓存中的无效凭证 =====
        try:
            backend_creds = await self._backend.list_credentials()
            redis_only_creds = [c for c in backend_creds if c not in all_creds]

            if redis_only_creds:
                log.warning(f"⚠️ 发现 {len(redis_only_creds)} 个仅存在于缓存中的凭证（文件已被删除），正在清理...")

                # ✅ 清理无效缓存：删除Redis中存在但文件不存在的凭证
                cleanup_count = 0
                for cred_name in redis_only_creds:
                    try:
                        await self._backend.delete_credential(cred_name)
                        cleanup_count += 1
                        log.debug(f"已清理无效缓存: {cred_name}")
                    except Exception as cleanup_error:
                        log.error(f"清理无效缓存失败 {cred_name}: {cleanup_error}")

                log.info(f"✅ 已清理 {cleanup_count}/{len(redis_only_creds)} 个无效缓存条目")

        except Exception as e:
            log.debug(f"读取缓存凭证列表失败（不影响使用）: {e}")

        # ✅ 只返回文件系统中实际存在的凭证（单一真实来源）
        return sorted(list(all_creds))
    
    async def delete_credential(self, filename: str) -> bool:
        """
        删除凭证 - 先删除文件（主存储），再清理 Redis 缓存
        """
        self._ensure_initialized()

        file_deleted = False

        # ===== 步骤1: 先删除文件系统中的凭证（主存储）=====
        try:
            import os

            # 使用与 store_credential 相同的路径逻辑
            creds_dir = os.getenv("CREDENTIALS_DIR")
            if not creds_dir:
                creds_dir = "/www/wwwroot/gcli2api/creds"
                if not os.path.exists(creds_dir):
                    creds_dir = "./creds"

            file_path = os.path.join(creds_dir, filename)

            if os.path.exists(file_path):
                os.remove(file_path)
                log.info(f"✅ 已删除凭证文件（主存储）: {filename}")
                file_deleted = True
            else:
                log.warning(f"凭证文件不存在: {filename}")

        except Exception as e:
            log.error(f"❌ 删除凭证文件失败: {filename} - {e}")
            return False

        # ===== 步骤2: 然后清理 Redis 缓存 =====
        try:
            await self._backend.delete_credential(filename)
            log.debug(f"已清理缓存: {filename}")
        except Exception as e:
            # 缓存清理失败不影响整体，因为文件已删除
            log.debug(f"清理缓存失败（不影响删除，文件已删除）: {filename} - {e}")

        return file_deleted
    
    # ============ 状态管理 ============
    
    async def update_credential_state(self, filename: str, state_updates: Dict[str, Any]) -> bool:
        """更新凭证状态"""
        self._ensure_initialized()
        return await self._backend.update_credential_state(filename, state_updates)
    
    async def get_credential_state(self, filename: str) -> Dict[str, Any]:
        """获取凭证状态"""
        self._ensure_initialized()
        return await self._backend.get_credential_state(filename)
    
    async def get_all_credential_states(self) -> Dict[str, Dict[str, Any]]:
        """获取所有凭证状态"""
        self._ensure_initialized()
        return await self._backend.get_all_credential_states()
    
    # ============ 配置管理 ============
    
    async def set_config(self, key: str, value: Any) -> bool:
        """设置配置项"""
        self._ensure_initialized()
        return await self._backend.set_config(key, value)
    
    async def get_config(self, key: str, default: Any = None) -> Any:
        """获取配置项"""
        self._ensure_initialized()
        return await self._backend.get_config(key, default)
    
    async def get_all_config(self) -> Dict[str, Any]:
        """获取所有配置"""
        self._ensure_initialized()
        return await self._backend.get_all_config()
    
    async def delete_config(self, key: str) -> bool:
        """删除配置项"""
        self._ensure_initialized()
        return await self._backend.delete_config(key)
    
    # ============ 使用统计管理 ============
    
    async def update_usage_stats(self, filename: str, stats_updates: Dict[str, Any]) -> bool:
        """更新使用统计"""
        self._ensure_initialized()
        return await self._backend.update_usage_stats(filename, stats_updates)
    
    async def get_usage_stats(self, filename: str) -> Dict[str, Any]:
        """获取使用统计"""
        self._ensure_initialized()
        return await self._backend.get_usage_stats(filename)
    
    async def get_all_usage_stats(self) -> Dict[str, Dict[str, Any]]:
        """获取所有使用统计"""
        self._ensure_initialized()
        return await self._backend.get_all_usage_stats()
    
    # ============ 工具方法 ============
    
    async def export_credential_to_json(self, filename: str, output_path: str = None) -> bool:
        """将凭证导出为JSON文件"""
        self._ensure_initialized()
        if hasattr(self._backend, 'export_credential_to_json'):
            return await self._backend.export_credential_to_json(filename, output_path)
        # MongoDB后端的fallback实现
        credential_data = await self.get_credential(filename)
        if credential_data is None:
            return False
        
        if output_path is None:
            output_path = f"{filename}.json"
        
        import aiofiles
        try:
            async with aiofiles.open(output_path, "w", encoding="utf-8") as f:
                await f.write(json.dumps(credential_data, indent=2, ensure_ascii=False))
            return True
        except Exception:
            return False
    
    async def import_credential_from_json(self, json_path: str, filename: str = None) -> bool:
        """从JSON文件导入凭证"""
        self._ensure_initialized()
        if hasattr(self._backend, 'import_credential_from_json'):
            return await self._backend.import_credential_from_json(json_path, filename)
        # MongoDB后端的fallback实现
        try:
            import aiofiles
            async with aiofiles.open(json_path, "r", encoding="utf-8") as f:
                content = await f.read()
            
            credential_data = json.loads(content)
            
            if filename is None:
                filename = os.path.basename(json_path)
            
            return await self.store_credential(filename, credential_data)
        except Exception:
            return False
    
    def get_backend_type(self) -> str:
        """获取当前存储后端类型"""
        if not self._backend:
            return "none"
        
        # 检查后端类型
        backend_class_name = self._backend.__class__.__name__
        if "File" in backend_class_name or "file" in backend_class_name.lower():
            return "file"
        elif "MongoDB" in backend_class_name or "mongo" in backend_class_name.lower():
            return "mongodb"
        elif "Redis" in backend_class_name or "redis" in backend_class_name.lower():
            return "redis"
        else:
            return "unknown"
    
    async def get_backend_info(self) -> Dict[str, Any]:
        """获取存储后端信息"""
        self._ensure_initialized()
        
        backend_type = self.get_backend_type()
        info = {
            "backend_type": backend_type,
            "initialized": self._initialized
        }
        
        # 获取底层存储信息
        if hasattr(self._backend, 'get_database_info'):
            try:
                db_info = await self._backend.get_database_info()
                info.update(db_info)
            except Exception as e:
                info["database_error"] = str(e)
        else:
            backend_type = self.get_backend_type()
            if backend_type == "file":
                info.update({
                    "credentials_dir": getattr(self._backend, '_credentials_dir', None),
                    "state_file": getattr(self._backend, '_state_file', None),
                    "config_file": getattr(self._backend, '_config_file', None)
                })
            elif backend_type == "redis":
                info.update({
                    "redis_url": getattr(self._backend, '_redis_url', None),
                    "connection_pool_size": getattr(self._backend, '_pool_size', None)
                })
        
        return info


# 全局存储适配器实例
_storage_adapter: Optional[StorageAdapter] = None


async def get_storage_adapter() -> StorageAdapter:
    """获取全局存储适配器实例"""
    global _storage_adapter
    
    if _storage_adapter is None:
        _storage_adapter = StorageAdapter()
        await _storage_adapter.initialize()
    
    return _storage_adapter


async def close_storage_adapter():
    """关闭全局存储适配器"""
    global _storage_adapter
    
    if _storage_adapter:
        await _storage_adapter.close()
        _storage_adapter = None
