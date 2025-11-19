"""
凭证管理器 V2 - 轮询机制版本
实现随机选择凭证、失败重试、代理绑定等功能
"""
import asyncio
import random
import time
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional, Tuple, Set
from contextlib import asynccontextmanager
from enum import Enum

from config import is_mongodb_mode
from log import log
from .storage_adapter import get_storage_adapter
from .google_oauth_api import fetch_user_email_from_file, Credentials
from .task_manager import task_manager
from .proxy_pool_manager import get_proxy_pool_manager
import re


def parse_cooldown_duration(text: str) -> Optional[float]:
    """
    解析冷却时间字符串，返回秒数

    支持格式:
    - "after 14h05m45s" -> 50745秒
    - "after 2h30m" -> 9000秒
    - "after 45m" -> 2700秒
    - "after 30s" -> 30秒

    Args:
        text: 包含冷却时间的文本

    Returns:
        冷却秒数，解析失败返回None
    """
    if not text:
        return None

    try:
        # 匹配 "after XXhXXmXXs" 格式
        pattern = r'after\s+(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?'
        match = re.search(pattern, text, re.IGNORECASE)

        if not match:
            return None

        hours = int(match.group(1) or 0)
        minutes = int(match.group(2) or 0)
        seconds = int(match.group(3) or 0)

        total_seconds = hours * 3600 + minutes * 60 + seconds

        if total_seconds > 0:
            log.debug(f"解析冷却时间: {text} -> {total_seconds}秒 ({hours}h {minutes}m {seconds}s)")
            return float(total_seconds)

        return None

    except Exception as e:
        log.error(f"解析冷却时间失败: {text} - {e}")
        return None


class CredentialStatus(Enum):
    """凭证状态枚举"""
    ACTIVE = "active"      # 活跃可用
    FAILED = "failed"      # 测试失败，在失效区
    DISABLED = "disabled"  # 手动禁用
    COOLDOWN = "cooldown"  # 冷却中（429限流）
    TESTING = "testing"    # 正在测试中


class CredentialManagerV2:
    """
    轮询版凭证管理器
    - 随机选择凭证（加权平均）
    - 失败自动重试（最多5次）
    - 支持代理IP绑定
    - 凭证健康检查
    """

    def __init__(self):
        # 核心状态
        self._initialized = False
        self._storage_adapter = None

        # 凭证池管理
        self._credentials_pool: Dict[str, Dict[str, Any]] = {}  # {credential_name: credential_info}
        self._active_credentials: List[str] = []  # 活跃凭证列表
        self._failed_credentials: Set[str] = set()  # 失效凭证集合

        # 调用统计
        self._call_statistics: Dict[str, int] = {}  # {credential_name: call_count}
        self._last_used_credential: Optional[str] = None

        # 并发控制
        self._state_lock = asyncio.Lock()
        self._operation_lock = asyncio.Lock()

        # 工作线程控制
        self._shutdown_event = asyncio.Event()
        self._background_task = None

        # 重试配置
        self.max_retry_attempts = 5
        self.retry_delay = 1.0  # 秒

        # Onboarding state
        self._onboarding_complete = False
        self._onboarding_checked = False

    async def initialize(self):
        """初始化凭证管理器"""
        async with self._state_lock:
            if self._initialized:
                return

            # 初始化存储适配器
            self._storage_adapter = await get_storage_adapter()

            # 启动后台工作线程
            await self._start_background_workers()

            # 发现并加载凭证
            await self._discover_and_load_credentials()

            self._initialized = True

            # 获取真实的存储后端类型
            storage_type = "Unknown"
            if self._storage_adapter and self._storage_adapter._backend:
                backend_class_name = self._storage_adapter._backend.__class__.__name__
                if "Redis" in backend_class_name:
                    storage_type = "Redis"
                elif "Mongo" in backend_class_name:
                    storage_type = "MongoDB"
                elif "Postgres" in backend_class_name:
                    storage_type = "PostgreSQL"
                elif "File" in backend_class_name:
                    storage_type = "File"

            log.info(f"凭证管理器V2初始化完成 - 存储后端: {storage_type}, 轮询模式已启用")

    async def close(self):
        """清理资源"""
        log.debug("关闭凭证管理器V2...")

        # 设置关闭标志
        self._shutdown_event.set()

        # 等待后台任务结束
        if self._background_task:
            try:
                await asyncio.wait_for(self._background_task, timeout=5.0)
            except asyncio.TimeoutError:
                log.warning("后台任务未在超时时间内完成")
                if not self._background_task.done():
                    self._background_task.cancel()

        self._initialized = False
        log.debug("凭证管理器V2已关闭")

    async def _start_background_workers(self):
        """启动后台工作线程"""
        self._background_task = task_manager.create_task(
            self._background_worker(),
            name="credential_v2_background_worker"
        )

    async def _background_worker(self):
        """后台工作线程，处理定期任务"""
        while not self._shutdown_event.is_set():
            try:
                # 每30秒检查一次凭证更新
                await asyncio.wait_for(self._shutdown_event.wait(), timeout=30.0)
                if self._shutdown_event.is_set():
                    break

                # ✅ 检查并恢复冷却结束的凭证
                await self._check_and_restore_cooldown_credentials()

                # 重新发现凭证（热更新）
                await self._discover_and_load_credentials()

                # 打印统计信息（调试用）
                if self._call_statistics:
                    total_calls = sum(self._call_statistics.values())
                    if total_calls > 0:
                        log.debug(f"凭证调用统计: {self._call_statistics}")

            except asyncio.TimeoutError:
                continue
            except Exception as e:
                log.error(f"后台工作线程错误: {e}")
                await asyncio.sleep(5)

    async def _check_and_restore_cooldown_credentials(self):
        """检查并恢复冷却结束的凭证"""
        try:
            current_time = time.time()
            restored_count = 0

            for credential_name, credential_info in list(self._credentials_pool.items()):
                # 检查是否处于冷却状态
                if credential_info.get("status") != CredentialStatus.COOLDOWN:
                    continue

                cooldown_until = credential_info.get("state", {}).get("cooldown_until", 0)

                # 检查冷却是否已结束
                if cooldown_until > 0 and current_time >= cooldown_until:
                    # 恢复凭证到活跃状态
                    if credential_name not in self._active_credentials:
                        self._active_credentials.append(credential_name)

                    # 更新内存状态
                    credential_info["status"] = CredentialStatus.ACTIVE
                    credential_info["state"]["cooldown_until"] = 0

                    # 持久化状态
                    await self._storage_adapter.update_credential_state(
                        credential_name,
                        {"cooldown_until": 0}
                    )

                    restored_count += 1
                    log.info(f"✅ 凭证冷却已结束，已恢复到活跃状态: {credential_name}")

            if restored_count > 0:
                log.info(f"本次检查恢复了 {restored_count} 个凭证")

        except Exception as e:
            log.error(f"检查冷却凭证失败: {e}")

    async def _discover_and_load_credentials(self):
        """发现和加载所有凭证"""
        try:
            # 从存储获取所有凭证
            all_credentials = await self._storage_adapter.list_credentials()
            total_found = len(all_credentials)

            if not all_credentials:
                log.warning("未发现任何凭证文件")
                return

            log.debug(f"发现 {total_found} 个凭证文件，开始加载...")

            # 批量获取所有凭证状态和数据
            all_states = await self._storage_adapter.get_all_credential_states()

            # 清空当前池
            self._credentials_pool.clear()
            self._active_credentials.clear()
            self._failed_credentials.clear()

            # 统计加载情况
            loaded_count = 0
            failed_count = 0
            skipped_empty = 0

            for credential_name in all_credentials:
                try:
                    # 获取凭证数据
                    credential_data = await self._storage_adapter.get_credential(credential_name)
                    if not credential_data:
                        skipped_empty += 1
                        log.warning(f"跳过空凭证: {credential_name}")
                        continue

                    # 验证凭证数据完整性
                    if not isinstance(credential_data, dict):
                        skipped_empty += 1
                        log.warning(f"跳过无效凭证（非字典类型）: {credential_name}")
                        continue

                    # 获取凭证状态
                    normalized_name = credential_name
                    if hasattr(self._storage_adapter._backend, '_normalize_filename'):
                        normalized_name = self._storage_adapter._backend._normalize_filename(credential_name)

                    state = all_states.get(normalized_name, {})

                    # ✅ 智能合并：如果内存中有更新的错误状态，保留内存状态
                    if credential_name in self._credentials_pool:
                        existing_state = self._credentials_pool[credential_name].get("state", {})
                        existing_error_time = existing_state.get("last_error_time", 0)
                        storage_error_time = state.get("last_error_time", 0)

                        # 如果内存中的错误时间更新，保留内存中的error_codes和last_error_time
                        if existing_error_time > storage_error_time:
                            log.debug(f"✅ 保留凭证 {credential_name} 内存中更新的错误状态（内存: {existing_error_time}, 存储: {storage_error_time}）")
                            state["error_codes"] = existing_state.get("error_codes", [])
                            state["last_error_time"] = existing_error_time

                    # 构建凭证信息
                    credential_info = {
                        "name": credential_name,
                        "data": credential_data,
                        "state": state,
                        "status": self._determine_credential_status(state),
                        "proxy": state.get("proxy_url"),  # 凭证绑定的专属代理
                        "proxy_url": state.get("proxy_url"),  # 兼容字段
                        "call_count": self._call_statistics.get(credential_name, 0),
                        "last_used": state.get("last_used", 0),
                        "error_count": len(state.get("error_codes", [])),
                    }

                    # 添加到池中
                    self._credentials_pool[credential_name] = credential_info
                    loaded_count += 1

                    # 根据状态分类
                    if credential_info["status"] == CredentialStatus.ACTIVE:
                        self._active_credentials.append(credential_name)
                    elif credential_info["status"] == CredentialStatus.FAILED:
                        self._failed_credentials.add(credential_name)

                except Exception as e:
                    failed_count += 1
                    log.error(f"加载凭证 {credential_name} 失败: {e}")
                    continue

            # 详细日志统计
            log.info(f"凭证池已更新: 活跃={len(self._active_credentials)}, "
                    f"失效={len(self._failed_credentials)}, "
                    f"总计={len(self._credentials_pool)}")

            if skipped_empty > 0 or failed_count > 0:
                log.warning(f"凭证加载统计: 发现={total_found}, 成功={loaded_count}, "
                           f"空数据={skipped_empty}, 失败={failed_count}")

        except Exception as e:
            log.error(f"发现凭证失败: {e}")

    def _determine_credential_status(self, state: Dict[str, Any]) -> CredentialStatus:
        """根据状态确定凭证状态"""
        if state.get("disabled", False):
            return CredentialStatus.DISABLED
        elif state.get("cooldown_until", 0) > time.time():
            # 冷却中
            return CredentialStatus.COOLDOWN
        elif state.get("test_failed", False):
            return CredentialStatus.FAILED
        else:
            return CredentialStatus.ACTIVE

    async def get_valid_credential_with_retry(self) -> Optional[Tuple[str, Dict[str, Any]]]:
        """
        获取有效凭证，支持失败重试
        返回: (credential_name, credential_data) 或 None
        """
        async with self._operation_lock:
            if not self._active_credentials:
                await self._discover_and_load_credentials()
                if not self._active_credentials:
                    log.error("没有可用的活跃凭证")
                    return None

            # 记录已尝试的凭证，避免重复
            tried_credentials = set()
            last_error = None

            for attempt in range(self.max_retry_attempts):
                try:
                    # 选择一个未尝试过的凭证
                    available = [c for c in self._active_credentials if c not in tried_credentials]

                    if not available:
                        # 如果所有凭证都试过了，重置尝试列表
                        if len(tried_credentials) >= len(self._active_credentials):
                            log.warning(f"所有 {len(self._active_credentials)} 个凭证都已尝试，重新开始")
                            tried_credentials.clear()
                            available = self._active_credentials.copy()

                    if not available:
                        log.error("没有可用凭证进行重试")
                        break

                    # 随机选择凭证（加权随机）
                    selected_name = self._select_credential_weighted(available)
                    tried_credentials.add(selected_name)

                    log.info(f"尝试 {attempt + 1}/{self.max_retry_attempts}: 使用凭证 {selected_name}")

                    # 获取凭证数据
                    credential_info = self._credentials_pool.get(selected_name)
                    if not credential_info:
                        log.error(f"凭证信息未找到: {selected_name}")
                        continue

                    # 检查并刷新token
                    credential_data = await self._prepare_credential(selected_name, credential_info)
                    if not credential_data:
                        log.warning(f"凭证准备失败: {selected_name}")
                        # ✅ 标记为失败并继续，错误码600表示Token刷新失败
                        await self._mark_credential_failed(selected_name, error_code=600)
                        continue

                    # 更新统计
                    self._update_usage_statistics(selected_name)

                    # 返回凭证数据和代理配置
                    result_data = credential_data.copy()

                    # 获取代理 - 优先使用凭证绑定的专属代理
                    try:
                        # 1. 优先：使用凭证绑定的专属代理（固定绑定）
                        credential_proxy = credential_info.get("proxy") or credential_info.get("state", {}).get("proxy_url")

                        if credential_proxy:
                            # 凭证有绑定专属代理，使用固定代理
                            result_data["__proxy__"] = credential_proxy
                            log.info(f"✅ 凭证 {selected_name} 使用绑定的专属代理: {credential_proxy}")
                        else:
                            # 2. 回退：凭证没有绑定专属代理，从代理池随机获取
                            proxy_manager = await get_proxy_pool_manager()
                            proxy_url = await proxy_manager.get_random_proxy()
                            if proxy_url:
                                result_data["__proxy__"] = proxy_url
                                log.debug(f"凭证 {selected_name} 使用代理池中的随机代理: {proxy_url}")
                            else:
                                log.debug(f"凭证 {selected_name} 无专属代理且代理池为空，不使用代理")
                    except Exception as e:
                        log.warning(f"获取代理失败: {e}")

                    return selected_name, result_data

                except Exception as e:
                    log.error(f"获取凭证时发生异常 (尝试 {attempt + 1}/{self.max_retry_attempts}): {e}")
                    last_error = e

                    # 延迟后重试
                    if attempt < self.max_retry_attempts - 1:
                        await asyncio.sleep(self.retry_delay * (attempt + 1))
                    continue

            log.error(f"所有 {self.max_retry_attempts} 次重试均失败")
            if last_error:
                log.error(f"最后的错误: {last_error}")

            return None

    def _select_credential_weighted(self, available_credentials: List[str]) -> str:
        """
        加权随机选择凭证
        权重基于: 调用次数越少，权重越高
        """
        if len(available_credentials) == 1:
            return available_credentials[0]

        # 计算权重（反比于调用次数）
        weights = []
        min_calls = float('inf')
        max_calls = 0

        for cred_name in available_credentials:
            calls = self._call_statistics.get(cred_name, 0)
            min_calls = min(min_calls, calls)
            max_calls = max(max_calls, calls)
            weights.append((cred_name, calls))

        # 如果所有凭证调用次数相同，随机选择
        if min_calls == max_calls:
            return random.choice(available_credentials)

        # 计算反向权重（调用次数少的权重高）
        weighted_list = []
        for cred_name, calls in weights:
            # 权重 = (max_calls - calls + 1)
            weight = max_calls - calls + 1
            weighted_list.append((cred_name, weight))

        # 根据权重随机选择
        total_weight = sum(w for _, w in weighted_list)
        rand = random.uniform(0, total_weight)

        cumulative = 0
        for cred_name, weight in weighted_list:
            cumulative += weight
            if rand <= cumulative:
                return cred_name

        # 保底返回
        return available_credentials[0]

    async def _prepare_credential(self, credential_name: str, credential_info: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """准备凭证数据（包括token刷新）"""
        try:
            credential_data = credential_info["data"].copy()

            # 检查refresh_token
            if "refresh_token" not in credential_data or not credential_data["refresh_token"]:
                log.warning(f"凭证缺少refresh_token: {credential_name}")
                return None

            # 兼容性处理
            if 'type' not in credential_data and all(key in credential_data for key in ['client_id', 'refresh_token']):
                credential_data['type'] = 'authorized_user'

            if "access_token" in credential_data and "token" not in credential_data:
                credential_data["token"] = credential_data["access_token"]
            if "scope" in credential_data and "scopes" not in credential_data:
                credential_data["scopes"] = credential_data["scope"].split()

            # 检查是否需要刷新token
            if await self._should_refresh_token(credential_data):
                log.debug(f"Token需要刷新: {credential_name}")
                refreshed_data = await self._refresh_token(credential_data, credential_name)
                if refreshed_data:
                    credential_data = refreshed_data
                    # 更新缓存
                    credential_info["data"] = refreshed_data
                    log.info(f"Token刷新成功: {credential_name}")
                else:
                    log.error(f"Token刷新失败: {credential_name}")
                    return None

            return credential_data

        except Exception as e:
            log.error(f"准备凭证失败 {credential_name}: {e}")
            return None

    async def _mark_credential_failed(self, credential_name: str, error_code: Optional[int] = None):
        """
        标记凭证为失败状态

        Args:
            credential_name: 凭证名称
            error_code: 可选的错误码（如401、403、600、601等），将被记录到error_codes列表
        """
        try:
            # 从活跃列表移除
            if credential_name in self._active_credentials:
                self._active_credentials.remove(credential_name)

            # 添加到失败集合
            self._failed_credentials.add(credential_name)

            # 更新状态
            if credential_name in self._credentials_pool:
                self._credentials_pool[credential_name]["status"] = CredentialStatus.FAILED

            # ✅ 准备状态更新数据
            state_updates = {
                "test_failed": True,
                "last_failure": time.time()
            }

            # ✅ 如果提供了error_code，添加到error_codes列表
            if error_code:
                current_state = self._credentials_pool.get(credential_name, {}).get("state", {})
                error_codes = current_state.get("error_codes", [])

                if error_code not in error_codes:
                    error_codes.append(error_code)
                    if len(error_codes) > 10:
                        error_codes = error_codes[-10:]

                state_updates["error_codes"] = error_codes
                state_updates["last_error_time"] = time.time()

                # 同时更新内存中的状态
                if credential_name in self._credentials_pool:
                    self._credentials_pool[credential_name]["state"]["error_codes"] = error_codes
                    self._credentials_pool[credential_name]["state"]["last_error_time"] = time.time()
                    self._credentials_pool[credential_name]["error_count"] = len(error_codes)

                # ✅ 检查是否需要自动禁用（600/601错误码）
                from config import get_auto_ban_error_codes, get_auto_ban_enabled
                try:
                    auto_ban_enabled = await get_auto_ban_enabled()
                    auto_ban_codes = await get_auto_ban_error_codes()

                    if auto_ban_enabled and error_code in auto_ban_codes:
                        # 自动禁用凭证
                        state_updates["disabled"] = True
                        if credential_name in self._credentials_pool:
                            self._credentials_pool[credential_name]["status"] = CredentialStatus.DISABLED
                            self._credentials_pool[credential_name]["state"]["disabled"] = True
                        log.warning(f"凭证已自动禁用（错误码 {error_code}）: {credential_name}")
                    else:
                        log.warning(f"凭证已标记为失败（错误码 {error_code}）: {credential_name}")
                except Exception as e:
                    log.error(f"检查自动禁用设置失败: {e}")
                    log.warning(f"凭证已标记为失败（错误码 {error_code}）: {credential_name}")
            else:
                log.warning(f"凭证已标记为失败: {credential_name}")

            # 持久化状态
            await self._storage_adapter.update_credential_state(
                credential_name,
                state_updates
            )

        except Exception as e:
            log.error(f"标记凭证失败时出错 {credential_name}: {e}")

    def _update_usage_statistics(self, credential_name: str):
        """更新使用统计"""
        # 更新调用计数
        if credential_name not in self._call_statistics:
            self._call_statistics[credential_name] = 0
        self._call_statistics[credential_name] += 1

        # 更新最后使用时间
        if credential_name in self._credentials_pool:
            self._credentials_pool[credential_name]["last_used"] = time.time()
            self._credentials_pool[credential_name]["call_count"] = self._call_statistics[credential_name]

        self._last_used_credential = credential_name

    async def record_api_call_result(self, credential_name: str, success: bool, error_code: Optional[int] = None, error_message: Optional[str] = None):
        """
        记录API调用结果

        Args:
            credential_name: 凭证名称
            success: 是否成功
            error_code: 错误码（如429, 401等）
            error_message: 错误消息（用于解析429冷却时间）
        """
        try:
            state_updates = {}

            if success:
                state_updates["last_success"] = time.time()
                state_updates["error_codes"] = []

                # 清除冷却状态
                if "cooldown_until" in self._credentials_pool.get(credential_name, {}).get("state", {}):
                    state_updates["cooldown_until"] = 0

                # 如果之前在失败状态，恢复到活跃
                if credential_name in self._failed_credentials:
                    self._failed_credentials.remove(credential_name)
                    if credential_name not in self._active_credentials:
                        self._active_credentials.append(credential_name)
                    state_updates["test_failed"] = False
                    log.info(f"凭证已恢复到活跃状态: {credential_name}")

            elif error_code:
                # 记录错误码
                current_state = self._credentials_pool.get(credential_name, {}).get("state", {})
                error_codes = current_state.get("error_codes", [])

                # ✅ 修复：无论error_code是否已存在，都要更新last_error_time
                state_updates["last_error_time"] = time.time()  # 记录最后错误时间

                # 只在error_code不存在时才添加到列表
                if error_code not in error_codes:
                    error_codes.append(error_code)
                    if len(error_codes) > 10:
                        error_codes = error_codes[-10:]
                    state_updates["error_codes"] = error_codes
                else:
                    # ✅ 即使错误码已存在，也要确保error_codes被更新（触发存储写入）
                    state_updates["error_codes"] = error_codes
                    log.debug(f"凭证 {credential_name} 再次遇到错误码 {error_code}（已记录）")

                # ✅ 处理429限流错误 - 设置冷却时间
                if error_code == 429:
                    cooldown_seconds = None

                    # 尝试从错误消息解析冷却时间
                    if error_message:
                        cooldown_seconds = parse_cooldown_duration(error_message)

                    # 如果解析失败，使用默认冷却时间（15分钟）
                    if cooldown_seconds is None:
                        cooldown_seconds = 15 * 60  # 默认15分钟
                        log.warning(f"429错误未能解析冷却时间，使用默认值: {cooldown_seconds}秒")

                    # 设置冷却结束时间
                    cooldown_until = time.time() + cooldown_seconds
                    state_updates["cooldown_until"] = cooldown_until

                    # 从活跃列表移除
                    if credential_name in self._active_credentials:
                        self._active_credentials.remove(credential_name)

                    # 更新内存状态
                    if credential_name in self._credentials_pool:
                        self._credentials_pool[credential_name]["status"] = CredentialStatus.COOLDOWN
                        self._credentials_pool[credential_name]["state"]["cooldown_until"] = cooldown_until

                    # 格式化剩余时间用于日志
                    hours = int(cooldown_seconds // 3600)
                    minutes = int((cooldown_seconds % 3600) // 60)
                    seconds = int(cooldown_seconds % 60)
                    time_str = f"{hours}h{minutes:02d}m{seconds:02d}s"

                    log.warning(f"凭证 {credential_name} 遭遇429限流，冷却时间: {time_str}")

                # 检查是否需要标记为失败（401/403等认证错误）
                elif error_code in [401, 403]:
                    log.warning(f"凭证遇到错误 {error_code}: {credential_name}")
                    # ✅ 认证错误，标记为失败并记录错误码（会自动检查是否需要禁用）
                    await self._mark_credential_failed(credential_name, error_code=error_code)

            if state_updates:
                # 先立即更新内存中的状态（确保前端能立即看到）
                if credential_name in self._credentials_pool:
                    self._credentials_pool[credential_name]["state"].update(state_updates)
                    self._credentials_pool[credential_name]["error_count"] = len(state_updates.get("error_codes", []))
                    log.info(f"✅ 已实时更新凭证内存状态: {credential_name}, 错误码: {error_code if error_code else '成功'}")

                # ✅ 然后写入存储，增加重试机制
                max_retries = 3
                for retry in range(max_retries):
                    try:
                        await self._storage_adapter.update_credential_state(credential_name, state_updates)
                        log.debug(f"已持久化凭证状态到存储: {credential_name}")
                        break  # 成功则退出重试循环
                    except Exception as e:
                        if retry < max_retries - 1:
                            log.warning(f"持久化凭证状态失败，正在重试 ({retry + 1}/{max_retries}): {credential_name} - {e}")
                            await asyncio.sleep(0.5 * (retry + 1))  # 递增延迟：0.5s, 1s, 1.5s
                        else:
                            log.error(f"❌ 持久化凭证状态最终失败（已重试{max_retries}次，内存已更新）: {credential_name} - {e}")

        except Exception as e:
            log.error(f"记录API调用结果失败 {credential_name}: {e}")

    async def test_credential(self, credential_name: str) -> bool:
        """
        测试凭证是否正常
        返回: True=正常, False=失败
        """
        try:
            log.info(f"开始测试凭证: {credential_name}")

            credential_info = self._credentials_pool.get(credential_name)
            if not credential_info:
                log.error(f"凭证未找到: {credential_name}")
                return False

            # 准备凭证
            credential_data = await self._prepare_credential(credential_name, credential_info)
            if not credential_data:
                log.error(f"凭证准备失败: {credential_name}")
                # ✅ 标记为失败，错误码600表示Token刷新失败
                await self._mark_credential_failed(credential_name, error_code=600)
                return False

            # 执行测试请求（调用Gemini API的简单端点）
            from .google_chat_api import test_credential_connection
            success = await test_credential_connection(credential_data)

            if success:
                log.info(f"凭证测试成功: {credential_name}")
                # 更新状态为活跃
                if credential_name in self._failed_credentials:
                    self._failed_credentials.remove(credential_name)
                if credential_name not in self._active_credentials:
                    self._active_credentials.append(credential_name)

                await self._storage_adapter.update_credential_state(
                    credential_name,
                    {"test_failed": False, "last_test": time.time(), "test_result": "success"}
                )
            else:
                log.warning(f"凭证测试失败: {credential_name}")
                # ✅ 标记为失败，错误码601表示凭证测试失败
                await self._mark_credential_failed(credential_name, error_code=601)

            return success

        except Exception as e:
            log.error(f"测试凭证时出错 {credential_name}: {e}")
            return False

    async def set_credential_proxy(self, credential_name: str, proxy_url: Optional[str]):
        """
        设置凭证的专属代理（固定绑定）

        Args:
            credential_name: 凭证文件名
            proxy_url: 代理URL（如 socks5://user:pass@host:port），设置为 None 则解除绑定

        Returns:
            bool: 是否设置成功
        """
        try:
            # 检查凭证是否存在
            if credential_name not in self._credentials_pool:
                log.error(f"凭证不存在: {credential_name}")
                return False

            # 先立即更新内存中的代理配置
            if credential_name in self._credentials_pool:
                self._credentials_pool[credential_name]["proxy"] = proxy_url
                self._credentials_pool[credential_name]["state"]["proxy_url"] = proxy_url

            if proxy_url:
                log.info(f"✅ 已为凭证 {credential_name} 绑定专属代理: {proxy_url}")
            else:
                log.info(f"✅ 已解除凭证 {credential_name} 的代理绑定")

            # 然后持久化到存储
            try:
                await self._storage_adapter.update_credential_state(
                    credential_name,
                    {"proxy_url": proxy_url}
                )
                log.debug(f"已持久化凭证代理配置到存储: {credential_name}")
            except Exception as e:
                log.warning(f"持久化凭证代理配置失败（不影响使用，已更新内存）: {credential_name} - {e}")

            return True

        except Exception as e:
            log.error(f"设置凭证代理失败 {credential_name}: {e}")
            return False

    async def restore_failed_credential(self, credential_name: str):
        """从失效区恢复凭证到活跃状态"""
        try:
            if credential_name in self._failed_credentials:
                self._failed_credentials.remove(credential_name)

            if credential_name not in self._active_credentials:
                self._active_credentials.append(credential_name)

            if credential_name in self._credentials_pool:
                self._credentials_pool[credential_name]["status"] = CredentialStatus.ACTIVE

            await self._storage_adapter.update_credential_state(
                credential_name,
                {"test_failed": False, "restored_at": time.time()}
            )

            log.info(f"凭证已恢复到活跃状态: {credential_name}")
            return True

        except Exception as e:
            log.error(f"恢复凭证失败 {credential_name}: {e}")
            return False

    async def delete_credential(self, credential_name: str):
        """删除凭证"""
        try:
            # 先立即从内存中移除（确保操作立即生效）
            if credential_name in self._active_credentials:
                self._active_credentials.remove(credential_name)
            if credential_name in self._failed_credentials:
                self._failed_credentials.remove(credential_name)
            if credential_name in self._credentials_pool:
                del self._credentials_pool[credential_name]
            if credential_name in self._call_statistics:
                del self._call_statistics[credential_name]

            log.info(f"✅ 已从内存中删除凭证: {credential_name}")

            # 然后从存储中删除
            try:
                await self._storage_adapter.delete_credential(credential_name)
                log.info(f"✅ 已从存储中删除凭证: {credential_name}")
            except Exception as e:
                log.warning(f"从存储删除凭证失败（已从内存删除）: {credential_name} - {e}")

            return True

        except Exception as e:
            log.error(f"删除凭证失败 {credential_name}: {e}")
            return False

    async def get_credentials_status(self) -> Dict[str, Dict[str, Any]]:
        """获取所有凭证状态"""
        status_dict = {}
        current_time = time.time()

        for name, info in self._credentials_pool.items():
            # 获取代理配置（优先从 proxy 字段，回退到 state.proxy_url）
            proxy_url = info.get("proxy") or info.get("state", {}).get("proxy_url")

            # 获取冷却信息
            cooldown_until = info.get("state", {}).get("cooldown_until", 0)
            is_cooldown = cooldown_until > current_time
            cooldown_remaining = max(0, cooldown_until - current_time) if is_cooldown else 0

            status_dict[name] = {
                "status": info["status"].value,
                "proxy": proxy_url,  # 凭证绑定的专属代理
                "proxy_url": proxy_url,  # 兼容字段
                "call_count": info.get("call_count", 0),
                "last_used": info.get("last_used", 0),
                "error_count": info.get("error_count", 0),
                "error_codes": info.get("state", {}).get("error_codes", []),
                "user_email": info.get("state", {}).get("user_email"),
                "test_failed": info["status"] == CredentialStatus.FAILED,
                "disabled": info["status"] == CredentialStatus.DISABLED,
                "cooldown": is_cooldown,  # 是否正在冷却
                "cooldown_until": cooldown_until,  # 冷却结束时间戳
                "cooldown_remaining": cooldown_remaining,  # 剩余冷却秒数
            }

        return status_dict

    async def get_statistics(self) -> Dict[str, Any]:
        """获取统计信息"""
        total_calls = sum(self._call_statistics.values())

        # 计算分布均匀度
        distribution_variance = 0
        if total_calls > 0 and len(self._call_statistics) > 1:
            avg_calls = total_calls / len(self._call_statistics)
            variance = sum((count - avg_calls) ** 2 for count in self._call_statistics.values())
            distribution_variance = (variance / len(self._call_statistics)) ** 0.5

        return {
            "total_credentials": len(self._credentials_pool),
            "active_credentials": len(self._active_credentials),
            "failed_credentials": len(self._failed_credentials),
            "total_calls": total_calls,
            "call_distribution": self._call_statistics.copy(),
            "distribution_variance": distribution_variance,
            "last_used_credential": self._last_used_credential,
        }

    # Token刷新相关方法（从原版继承）
    async def _should_refresh_token(self, credential_data: Dict[str, Any]) -> bool:
        """检查token是否需要刷新"""
        try:
            if not credential_data.get("access_token") and not credential_data.get("token"):
                return True

            expiry_str = credential_data.get("expiry")
            if not expiry_str:
                return True

            try:
                if isinstance(expiry_str, str):
                    if "+" in expiry_str:
                        file_expiry = datetime.fromisoformat(expiry_str)
                    elif expiry_str.endswith("Z"):
                        file_expiry = datetime.fromisoformat(expiry_str.replace('Z', '+00:00'))
                    else:
                        file_expiry = datetime.fromisoformat(expiry_str)
                else:
                    return True

                if file_expiry.tzinfo is None:
                    file_expiry = file_expiry.replace(tzinfo=timezone.utc)

                now = datetime.now(timezone.utc)
                time_left = (file_expiry - now).total_seconds()

                return time_left <= 300  # 5分钟缓冲

            except Exception:
                return True

        except Exception:
            return True

    async def _refresh_token(self, credential_data: Dict[str, Any], filename: str) -> Optional[Dict[str, Any]]:
        """刷新token并更新存储"""
        try:
            creds = Credentials.from_dict(credential_data)

            if not creds.refresh_token:
                return None

            await creds.refresh()

            if creds.access_token:
                credential_data["access_token"] = creds.access_token
                credential_data["token"] = creds.access_token

            if creds.expires_at:
                credential_data["expiry"] = creds.expires_at.isoformat()

            await self._storage_adapter.store_credential(filename, credential_data)

            return credential_data

        except Exception as e:
            log.error(f"Token刷新失败 {filename}: {e}")
            return None

    # 兼容性方法
    async def get_valid_credential(self) -> Optional[Tuple[str, Dict[str, Any]]]:
        """兼容旧接口"""
        return await self.get_valid_credential_with_retry()

    async def get_or_fetch_user_email(self, credential_name: str) -> Optional[str]:
        """获取用户邮箱"""
        try:
            credential_info = self._credentials_pool.get(credential_name)
            if not credential_info:
                return None

            cached_email = credential_info.get("state", {}).get("user_email")
            if cached_email:
                return cached_email

            email = await fetch_user_email_from_file(credential_info["data"])

            if email:
                await self._storage_adapter.update_credential_state(
                    credential_name,
                    {"user_email": email}
                )
                if credential_name in self._credentials_pool:
                    self._credentials_pool[credential_name]["state"]["user_email"] = email

            return email

        except Exception as e:
            log.error(f"获取用户邮箱失败 {credential_name}: {e}")
            return None

    async def set_cred_disabled(self, credential_name: str, disabled: bool):
        """设置凭证禁用状态"""
        try:
            # 先立即更新内存状态（确保操作立即生效）
            if disabled:
                # 禁用：从活跃列表移除
                if credential_name in self._active_credentials:
                    self._active_credentials.remove(credential_name)
                if credential_name in self._credentials_pool:
                    self._credentials_pool[credential_name]["status"] = CredentialStatus.DISABLED
                    self._credentials_pool[credential_name]["state"]["disabled"] = True
            else:
                # 启用：恢复到活跃状态
                if credential_name not in self._active_credentials:
                    self._active_credentials.append(credential_name)
                if credential_name in self._failed_credentials:
                    self._failed_credentials.remove(credential_name)
                if credential_name in self._credentials_pool:
                    self._credentials_pool[credential_name]["status"] = CredentialStatus.ACTIVE
                    self._credentials_pool[credential_name]["state"]["disabled"] = False

            action = "禁用" if disabled else "启用"
            log.info(f"✅ 已{action}凭证（内存）: {credential_name}")

            # 然后持久化到存储
            try:
                await self._storage_adapter.update_credential_state(
                    credential_name,
                    {"disabled": disabled}
                )
                log.debug(f"已持久化凭证{action}状态到存储: {credential_name}")
            except Exception as e:
                log.warning(f"持久化凭证状态失败（不影响使用，已更新内存）: {credential_name} - {e}")

            return True

        except Exception as e:
            log.error(f"设置凭证状态失败 {credential_name}: {e}")
            return False

    async def get_creds_status(self) -> Dict[str, Dict[str, Any]]:
        """兼容旧接口：获取所有凭证状态"""
        return await self.get_credentials_status()

    def increment_call_count(self):
        """兼容旧接口：增加调用计数"""
        # 新版本自动在get_valid_credential_with_retry中处理
        pass

    async def force_rotate_credential(self):
        """兼容旧接口：强制轮换（在轮询模式下无效）"""
        log.debug("轮询模式下不需要强制轮换")
        pass

    async def update_credential_state(self, credential_name: str, state_updates: Dict[str, Any]):
        """更新凭证状态"""
        try:
            success = await self._storage_adapter.update_credential_state(credential_name, state_updates)

            # 更新内存缓存
            if success and credential_name in self._credentials_pool:
                self._credentials_pool[credential_name]["state"].update(state_updates)

            return success

        except Exception as e:
            log.error(f"更新凭证状态失败 {credential_name}: {e}")
            return False

    async def force_refresh_credentials_pool(self):
        """
        强制刷新凭证池（公共方法）
        用于：
        1. 上传新凭证后立即刷新
        2. 修改凭证后立即刷新
        3. 手动触发刷新
        """
        try:
            log.info("开始强制刷新凭证池...")
            await self._discover_and_load_credentials()
            log.info("凭证池刷新完成")
            return True
        except Exception as e:
            log.error(f"强制刷新凭证池失败: {e}")
            return False


# 全局实例管理
_credential_manager_v2: Optional[CredentialManagerV2] = None

async def get_credential_manager() -> CredentialManagerV2:
    """获取全局凭证管理器实例"""
    global _credential_manager_v2

    if _credential_manager_v2 is None:
        _credential_manager_v2 = CredentialManagerV2()
        await _credential_manager_v2.initialize()

    return _credential_manager_v2