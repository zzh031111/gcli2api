#!/usr/bin/env python3
"""
强制激活所有凭证
清除所有失败标记，恢复所有凭证到活跃状态
"""
import asyncio
import sys
import os
import json

# 添加项目路径
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.storage_adapter import get_storage_adapter
from log import log


async def force_activate_all():
    """强制激活所有凭证"""
    try:
        storage_adapter = await get_storage_adapter()
        all_credentials = await storage_adapter.list_credentials()

        log.info(f"开始强制激活 {len(all_credentials)} 个凭证...")

        activated_count = 0

        for credential_name in all_credentials:
            try:
                # 清除所有失败和错误标记
                clean_state = {
                    "test_failed": False,
                    "disabled": False,
                    "error_codes": [],
                    "last_failure": None,
                    "last_error": None,
                    "restored_at": None,
                    "error_count": 0
                }

                # 更新状态
                await storage_adapter.update_credential_state(credential_name, clean_state)
                activated_count += 1

                if activated_count % 50 == 0:
                    log.info(f"已处理 {activated_count}/{len(all_credentials)} 个凭证...")

            except Exception as e:
                log.error(f"处理凭证 {credential_name} 失败: {e}")

        log.info("=" * 60)
        log.info(f"✅ 成功激活 {activated_count}/{len(all_credentials)} 个凭证")
        log.info("=" * 60)

        return activated_count

    except Exception as e:
        log.error(f"强制激活凭证时发生错误: {e}")
        import traceback
        traceback.print_exc()
        return 0


async def verify_redis_states():
    """验证 Redis 中的状态"""
    try:
        storage_adapter = await get_storage_adapter()
        all_credentials = await storage_adapter.list_credentials()

        log.info(f"\n开始验证 {len(all_credentials)} 个凭证的状态...")

        failed_count = 0
        active_count = 0

        # 只检查前10个凭证
        sample_size = min(10, len(all_credentials))

        for i, credential_name in enumerate(all_credentials[:sample_size]):
            try:
                state = await storage_adapter.get_credential_state(credential_name)

                is_failed = state.get("test_failed", False)
                is_disabled = state.get("disabled", False)

                if is_failed or is_disabled:
                    failed_count += 1
                    log.warning(f"凭证 {credential_name}: test_failed={is_failed}, disabled={is_disabled}")
                else:
                    active_count += 1

            except Exception as e:
                log.error(f"获取凭证状态失败 {credential_name}: {e}")

        log.info(f"\n样本检查结果（前{sample_size}个）:")
        log.info(f"  活跃: {active_count}")
        log.info(f"  失效: {failed_count}")

    except Exception as e:
        log.error(f"验证状态时发生错误: {e}")


async def main():
    """主函数"""
    log.info("=" * 60)
    log.info("开始强制激活所有凭证")
    log.info("=" * 60)

    # 步骤1: 强制激活
    activated_count = await force_activate_all()

    # 步骤2: 验证结果
    await verify_redis_states()

    log.info("\n" + "=" * 60)
    log.info(f"强制激活完成！激活了 {activated_count} 个凭证")
    log.info("=" * 60)
    log.info("\n请重启服务以使更改生效:")
    log.info("  docker restart gcli2api")


if __name__ == "__main__":
    asyncio.run(main())
