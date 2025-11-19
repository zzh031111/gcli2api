#!/usr/bin/env python3
"""
重置并恢复：清空 Redis，从文件系统恢复所有凭证
这将清除所有失败标记，恢复所有凭证到活跃状态
"""
import asyncio
import sys
import os
import json

# 添加项目路径
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.storage.redis_manager import RedisManager
from src.storage.file_storage_manager import FileStorageManager
from log import log

# 凭证目录
CREDS_DIR = "/www/wwwroot/gcli2api/creds"


async def clear_redis():
    """清空 Redis 中的所有凭证数据"""
    try:
        redis_manager = RedisManager()
        await redis_manager.initialize()

        log.info("开始清空 Redis 中的凭证数据...")

        # 删除所有凭证相关的键
        keys_patterns = ["cred:*", "state:*", "stats:*", "config:*"]

        for pattern in keys_patterns:
            keys = await redis_manager._client.keys(pattern)
            if keys:
                await redis_manager._client.delete(*keys)
                log.info(f"  删除 {len(keys)} 个 {pattern} 键")

        log.info("✅ Redis 清空完成")

        await redis_manager.close()
        return True

    except Exception as e:
        log.error(f"清空 Redis 失败: {e}")
        import traceback
        traceback.print_exc()
        return False


async def restore_from_files():
    """从文件系统恢复所有凭证到 Redis"""
    try:
        if not os.path.exists(CREDS_DIR):
            log.error(f"凭证目录不存在: {CREDS_DIR}")
            return 0

        # 初始化 Redis 管理器
        redis_manager = RedisManager()
        await redis_manager.initialize()

        # 获取所有凭证文件
        files = [f for f in os.listdir(CREDS_DIR) if f.endswith('.json')]

        if not files:
            log.error("没有找到任何凭证文件")
            await redis_manager.close()
            return 0

        log.info(f"开始从文件恢复 {len(files)} 个凭证...")

        restore_count = 0

        for filename in files:
            try:
                file_path = os.path.join(CREDS_DIR, filename)

                # 读取文件
                with open(file_path, 'r', encoding='utf-8') as f:
                    cred_data = json.load(f)

                # 保存到 Redis
                await redis_manager.store_credential(filename, cred_data)

                # 创建干净的状态（无失败标记）
                clean_state = {
                    "test_failed": False,
                    "disabled": False,
                    "error_codes": [],
                    "last_success": None,
                    "user_email": None
                }
                await redis_manager.update_credential_state(filename, clean_state)

                restore_count += 1

                if restore_count % 50 == 0:
                    log.info(f"  已恢复 {restore_count}/{len(files)} 个凭证...")

            except Exception as e:
                log.error(f"恢复凭证 {filename} 失败: {e}")

        log.info("=" * 60)
        log.info(f"✅ 恢复完成！成功恢复 {restore_count}/{len(files)} 个凭证")
        log.info("=" * 60)

        await redis_manager.close()
        return restore_count

    except Exception as e:
        log.error(f"恢复凭证时发生错误: {e}")
        import traceback
        traceback.print_exc()
        return 0


async def main():
    """主函数"""
    log.info("=" * 60)
    log.info("重置并恢复凭证系统")
    log.info("=" * 60)

    # 步骤1: 清空 Redis
    log.info("\n步骤 1/2: 清空 Redis...")
    if not await clear_redis():
        log.error("清空 Redis 失败，终止操作")
        return

    # 步骤2: 从文件恢复
    log.info("\n步骤 2/2: 从文件恢复凭证...")
    restore_count = await restore_from_files()

    log.info("\n" + "=" * 60)
    log.info(f"重置并恢复完成！恢复了 {restore_count} 个凭证")
    log.info("所有凭证已恢复为活跃状态，无失败标记")
    log.info("=" * 60)
    log.info("\n请重启服务以使更改生效:")
    log.info("  docker restart gcli2api")


if __name__ == "__main__":
    asyncio.run(main())
