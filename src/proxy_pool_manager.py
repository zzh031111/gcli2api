"""
代理池管理器 - 管理所有代理IP的添加、测试、选择和使用
"""
import asyncio
import random
import time
import json
import os
from typing import Dict, List, Optional, Any
from datetime import datetime
import httpx

from log import log


class ProxyStatus:
    """代理状态枚举"""
    ACTIVE = "active"      # 可用
    FAILED = "failed"      # 失败
    TESTING = "testing"    # 测试中
    DISABLED = "disabled"  # 禁用


class ProxyPoolManager:
    """
    代理池管理器
    - 管理多个代理IP
    - 支持测试代理连通性
    - 随机选择可用代理
    - 代理使用统计
    """

    def __init__(self, data_dir: str = "data/proxy"):
        self.data_dir = data_dir
        self.proxy_file = os.path.join(data_dir, "proxy_pool.json")
        self.proxy_pool: Dict[str, Dict[str, Any]] = {}
        self.active_proxies: List[str] = []
        self.last_used_index = 0
        self._lock = asyncio.Lock()

        # 确保数据目录存在
        os.makedirs(data_dir, exist_ok=True)

        # 初始化时加载代理池
        self._load_proxy_pool()

    def _load_proxy_pool(self):
        """从文件加载代理池"""
        if os.path.exists(self.proxy_file):
            try:
                with open(self.proxy_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    self.proxy_pool = data.get('proxies', {})
                    self._update_active_proxies()
                    log.info(f"加载了 {len(self.proxy_pool)} 个代理")
            except Exception as e:
                log.error(f"加载代理池失败: {e}")
                self.proxy_pool = {}
        else:
            log.debug("代理池文件不存在，创建空代理池")
            self.proxy_pool = {}

    def _save_proxy_pool(self):
        """保存代理池到文件"""
        try:
            with open(self.proxy_file, 'w', encoding='utf-8') as f:
                json.dump({
                    'proxies': self.proxy_pool,
                    'updated_at': datetime.now().isoformat()
                }, f, indent=2, ensure_ascii=False)
            log.debug("代理池已保存")
        except Exception as e:
            log.error(f"保存代理池失败: {e}")

    def _update_active_proxies(self):
        """更新可用代理列表"""
        self.active_proxies = [
            proxy_url for proxy_url, info in self.proxy_pool.items()
            if info.get('status') == ProxyStatus.ACTIVE
        ]
        log.debug(f"更新可用代理列表: {len(self.active_proxies)} 个")

    async def add_proxy(self, proxy_url: str, auto_test: bool = True) -> Dict[str, Any]:
        """
        添加代理到池中

        Args:
            proxy_url: 代理地址，格式如 socks5://user:pass@host:port
            auto_test: 是否自动测试代理

        Returns:
            添加结果
        """
        async with self._lock:
            # 检查代理是否已存在
            if proxy_url in self.proxy_pool:
                return {
                    'success': False,
                    'message': '代理已存在',
                    'proxy_url': proxy_url
                }

            # 添加代理信息
            proxy_info = {
                'url': proxy_url,
                'status': ProxyStatus.TESTING if auto_test else ProxyStatus.ACTIVE,
                'added_at': datetime.now().isoformat(),
                'last_tested': None,
                'last_used': None,
                'use_count': 0,
                'fail_count': 0,
                'response_time': None,
                'remark': self._parse_proxy_type(proxy_url)
            }

            self.proxy_pool[proxy_url] = proxy_info
            self._save_proxy_pool()

        # 自动测试代理
        if auto_test:
            test_result = await self.test_proxy(proxy_url)
            return test_result
        else:
            self._update_active_proxies()
            return {
                'success': True,
                'message': '代理已添加',
                'proxy_url': proxy_url
            }

    def _parse_proxy_type(self, proxy_url: str) -> str:
        """解析代理类型"""
        if proxy_url.startswith('socks5://'):
            return 'SOCKS5'
        elif proxy_url.startswith('http://'):
            return 'HTTP'
        elif proxy_url.startswith('https://'):
            return 'HTTPS'
        else:
            return 'UNKNOWN'

    async def test_proxy(self, proxy_url: str) -> Dict[str, Any]:
        """
        测试代理连通性

        Args:
            proxy_url: 要测试的代理地址

        Returns:
            测试结果
        """
        if proxy_url not in self.proxy_pool:
            return {
                'success': False,
                'message': '代理不存在',
                'proxy_url': proxy_url
            }

        async with self._lock:
            # 更新状态为测试中
            self.proxy_pool[proxy_url]['status'] = ProxyStatus.TESTING
            self._save_proxy_pool()

        log.info(f"开始测试代理: {proxy_url}")

        try:
            # 先简单测试代理格式是否正确
            import urllib.parse
            parsed = urllib.parse.urlparse(proxy_url)
            if not parsed.scheme or not parsed.hostname or not parsed.port:
                raise Exception("代理URL格式无效")

            # 使用asyncio.wait_for 添加额外的超时控制
            start_time = time.time()

            async def test_connection():
                async with httpx.AsyncClient(
                    proxy=proxy_url,
                    timeout=httpx.Timeout(3.0)
                ) as client:
                    return await client.get('https://www.google.com/generate_204')

            # 添加额外的超时保护
            response = await asyncio.wait_for(test_connection(), timeout=3.0)
            response_time = int((time.time() - start_time) * 1000)  # 毫秒

            if response.status_code == 204:
                # 测试成功
                async with self._lock:
                    self.proxy_pool[proxy_url].update({
                        'status': ProxyStatus.ACTIVE,
                        'last_tested': datetime.now().isoformat(),
                        'response_time': response_time,
                        'fail_count': 0
                    })
                    self._save_proxy_pool()
                    self._update_active_proxies()

                log.info(f"代理测试成功: {proxy_url} (响应时间: {response_time}ms)")

                return {
                    'success': True,
                    'message': '代理测试成功',
                    'proxy_url': proxy_url,
                    'response_time': response_time
                }
            else:
                raise Exception(f"状态码异常: {response.status_code}")

        except asyncio.TimeoutError:
            # 超时错误
            error_msg = "代理连接超时"
            log.warning(f"代理测试失败: {proxy_url} - {error_msg}")
            try:
                async with self._lock:
                    fail_count = self.proxy_pool[proxy_url].get('fail_count', 0) + 1
                    self.proxy_pool[proxy_url].update({
                        'status': ProxyStatus.FAILED,
                        'last_tested': datetime.now().isoformat(),
                        'fail_count': fail_count,
                        'last_error': error_msg
                    })
                    self._save_proxy_pool()
                    self._update_active_proxies()
            except Exception as save_error:
                log.error(f"保存代理测试失败结果时出错: {save_error}")

            return {
                'success': False,
                'message': f'代理测试失败: {error_msg}',
                'proxy_url': proxy_url
            }
        except Exception as e:
            # 其他错误
            error_msg = str(e)
            log.warning(f"代理测试失败: {proxy_url} - {error_msg}")
            try:
                async with self._lock:
                    fail_count = self.proxy_pool[proxy_url].get('fail_count', 0) + 1
                    self.proxy_pool[proxy_url].update({
                        'status': ProxyStatus.FAILED,
                        'last_tested': datetime.now().isoformat(),
                        'fail_count': fail_count,
                        'last_error': error_msg
                    })
                    self._save_proxy_pool()
                    self._update_active_proxies()
            except Exception as save_error:
                log.error(f"保存代理测试失败结果时出错: {save_error}")

            return {
                'success': False,
                'message': f'代理测试失败: {error_msg}',
                'proxy_url': proxy_url
            }

    async def test_all_proxies(self) -> Dict[str, Any]:
        """测试所有代理"""
        results = []
        success_count = 0
        failed_count = 0

        for proxy_url in list(self.proxy_pool.keys()):
            result = await self.test_proxy(proxy_url)
            results.append(result)

            if result['success']:
                success_count += 1
            else:
                failed_count += 1

        return {
            'success': True,
            'message': f'测试完成: {success_count} 成功, {failed_count} 失败',
            'results': results,
            'success_count': success_count,
            'failed_count': failed_count
        }

    async def remove_proxy(self, proxy_url: str) -> Dict[str, Any]:
        """
        从池中删除代理

        Args:
            proxy_url: 要删除的代理地址

        Returns:
            删除结果
        """
        async with self._lock:
            if proxy_url not in self.proxy_pool:
                return {
                    'success': False,
                    'message': '代理不存在',
                    'proxy_url': proxy_url
                }

            del self.proxy_pool[proxy_url]
            self._save_proxy_pool()
            self._update_active_proxies()

            log.info(f"删除代理: {proxy_url}")

            return {
                'success': True,
                'message': '代理已删除',
                'proxy_url': proxy_url
            }

    async def get_random_proxy(self) -> Optional[str]:
        """
        随机获取一个可用代理

        Returns:
            代理URL，如果没有可用代理则返回None
        """
        if not self.active_proxies:
            log.warning("没有可用的代理")
            return None

        # 随机选择一个代理
        proxy_url = random.choice(self.active_proxies)

        # 更新使用统计
        async with self._lock:
            if proxy_url in self.proxy_pool:
                self.proxy_pool[proxy_url]['use_count'] += 1
                self.proxy_pool[proxy_url]['last_used'] = datetime.now().isoformat()
                self._save_proxy_pool()

        log.debug(f"选择代理: {proxy_url}")
        return proxy_url

    async def get_next_proxy(self) -> Optional[str]:
        """
        轮询获取下一个可用代理

        Returns:
            代理URL，如果没有可用代理则返回None
        """
        if not self.active_proxies:
            log.warning("没有可用的代理")
            return None

        # 轮询选择下一个代理
        self.last_used_index = (self.last_used_index + 1) % len(self.active_proxies)
        proxy_url = self.active_proxies[self.last_used_index]

        # 更新使用统计
        async with self._lock:
            if proxy_url in self.proxy_pool:
                self.proxy_pool[proxy_url]['use_count'] += 1
                self.proxy_pool[proxy_url]['last_used'] = datetime.now().isoformat()
                self._save_proxy_pool()

        log.debug(f"选择代理(轮询): {proxy_url}")
        return proxy_url

    async def set_proxy_status(self, proxy_url: str, status: str) -> bool:
        """设置代理状态"""
        async with self._lock:
            if proxy_url in self.proxy_pool:
                self.proxy_pool[proxy_url]['status'] = status
                self._save_proxy_pool()
                self._update_active_proxies()
                return True
            return False

    async def get_proxy_list(self) -> List[Dict[str, Any]]:
        """获取所有代理列表"""
        proxy_list = []
        for proxy_url, info in self.proxy_pool.items():
            proxy_list.append({
                'url': proxy_url,
                'status': info.get('status'),
                'type': info.get('remark'),
                'use_count': info.get('use_count', 0),
                'fail_count': info.get('fail_count', 0),
                'response_time': info.get('response_time'),
                'last_tested': info.get('last_tested'),
                'last_used': info.get('last_used'),
                'added_at': info.get('added_at')
            })

        # 按状态和使用次数排序
        proxy_list.sort(key=lambda x: (
            0 if x['status'] == ProxyStatus.ACTIVE else 1,
            -x.get('use_count', 0)
        ))

        return proxy_list

    async def get_statistics(self) -> Dict[str, Any]:
        """获取代理池统计信息"""
        total = len(self.proxy_pool)
        active = len(self.active_proxies)
        failed = sum(1 for info in self.proxy_pool.values()
                    if info.get('status') == ProxyStatus.FAILED)
        disabled = sum(1 for info in self.proxy_pool.values()
                      if info.get('status') == ProxyStatus.DISABLED)

        # 计算总使用次数
        total_uses = sum(info.get('use_count', 0)
                        for info in self.proxy_pool.values())

        # 计算平均响应时间
        response_times = [info.get('response_time', 0)
                         for info in self.proxy_pool.values()
                         if info.get('response_time')]
        avg_response_time = (sum(response_times) / len(response_times)
                            if response_times else 0)

        return {
            'total': total,
            'active': active,
            'failed': failed,
            'disabled': disabled,
            'total_uses': total_uses,
            'avg_response_time': int(avg_response_time),
            'proxies': await self.get_proxy_list()
        }

    async def batch_add_proxies(self, proxy_list: List[str]) -> Dict[str, Any]:
        """批量添加代理"""
        results = []
        success_count = 0
        failed_count = 0

        for proxy_url in proxy_list:
            # 不自动测试，以加快添加速度
            result = await self.add_proxy(proxy_url, auto_test=False)
            results.append(result)

            if result['success']:
                success_count += 1
            else:
                failed_count += 1

        return {
            'success': True,
            'message': f'批量添加完成: {success_count} 成功, {failed_count} 失败',
            'results': results,
            'success_count': success_count,
            'failed_count': failed_count
        }

    async def enable_proxy(self, proxy_url: str) -> Dict[str, Any]:
        """启用代理"""
        success = await self.set_proxy_status(proxy_url, ProxyStatus.ACTIVE)
        if success:
            return {
                'success': True,
                'message': '代理已启用',
                'proxy_url': proxy_url
            }
        else:
            return {
                'success': False,
                'message': '代理不存在',
                'proxy_url': proxy_url
            }

    async def disable_proxy(self, proxy_url: str) -> Dict[str, Any]:
        """禁用代理"""
        success = await self.set_proxy_status(proxy_url, ProxyStatus.DISABLED)
        if success:
            return {
                'success': True,
                'message': '代理已禁用',
                'proxy_url': proxy_url
            }
        else:
            return {
                'success': False,
                'message': '代理不存在',
                'proxy_url': proxy_url
            }


# 全局代理池管理器实例
_proxy_pool_manager: Optional[ProxyPoolManager] = None


async def get_proxy_pool_manager() -> ProxyPoolManager:
    """获取全局代理池管理器实例"""
    global _proxy_pool_manager

    if _proxy_pool_manager is None:
        _proxy_pool_manager = ProxyPoolManager()

    return _proxy_pool_manager