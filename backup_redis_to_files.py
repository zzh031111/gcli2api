#!/usr/bin/env python3
"""
将 Redis 中的所有凭证备份到文件系统
实现双重存储：Redis（快速）+ 文件（持久）
"""
import asyncio
import sys
import os
import json

# 添加项目路径
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.storage_adapter import get_storage_adapter
from log import log

# 凭证文件目录
CREDS_DIR = "/www/wwwroot/gcli2api/creds"


async def backup_all_credentials():
    """将所有凭证从 Redis 备份到文件"""
    try:
        # 确保目录存在
        os.makedirs(CREDS_DIR, exist_ok=True)

        storage_adapter = await get_storage_adapter()
        all_credentials = await storage_adapter.list_credentials()

        if not all_credentials:
            log.warning("Redis 中没有找到任何凭证")
            return 0

        log.info(f"开始备份 {len(all_credentials)} 个凭证到文件系统...")

        backup_count = 0
        error_count = 0

        for credential_name in all_credentials:
            try:
                # 从 Redis 读取凭证数据
                cred_data = await storage_adapter.get_credential(credential_name)

                if not cred_data:
                    log.warning(f"凭证数据为空，跳过: {credential_name}")
                    error_count += 1
                    continue

                # 保存到文件
                file_path = os.path.join(CREDS_DIR, credential_name)

                with open(file_path, 'w', encoding='utf-8') as f:
                    json.dump(cred_data, f, ensure_ascii=False, indent=2)

                backup_count += 1

                if backup_count % 50 == 0:
                    log.info(f"已备份 {backup_count}/{len(all_credentials)} 个凭证...")

            except Exception as e:
                log.error(f"备份凭证 {credential_name} 失败: {e}")
                error_count += 1

        log.info("=" * 60)
        log.info(f"✅ 备份完成！")
        log.info(f"  成功: {backup_count} 个")
        log.info(f"  失败: {error_count} 个")
        log.info(f"  文件位置: {CREDS_DIR}")
        log.info("=" * 60)

        return backup_count

    except Exception as e:
        log.error(f"备份凭证时发生错误: {e}")
        import traceback
        traceback.print_exc()
        return 0


async def verify_backups():
    """验证备份的文件"""
    try:
        log.info("\n开始验证备份文件...")

        if not os.path.exists(CREDS_DIR):
            log.error(f"目录不存在: {CREDS_DIR}")
            return

        files = [f for f in os.listdir(CREDS_DIR) if f.endswith('.json')]

        log.info(f"找到 {len(files)} 个备份文件")

        # 检查前5个文件
        sample_size = min(5, len(files))

        for i, filename in enumerate(files[:sample_size]):
            try:
                file_path = os.path.join(CREDS_DIR, filename)
                file_size = os.path.getsize(file_path)

                with open(file_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)

                has_refresh_token = 'refresh_token' in data
                has_client_id = 'client_id' in data

                log.info(f"  {filename}: {file_size} 字节, "
                        f"refresh_token={'✓' if has_refresh_token else '✗'}, "
                        f"client_id={'✓' if has_client_id else '✗'}")

            except Exception as e:
                log.error(f"  {filename}: 验证失败 - {e}")

    except Exception as e:
        log.error(f"验证备份时发生错误: {e}")


async def main():
    """主函数"""
    log.info("=" * 60)
    log.info("将 Redis 凭证备份到文件系统")
    log.info("=" * 60)

    # 步骤1: 备份所有凭证
    backup_count = await backup_all_credentials()

    # 步骤2: 验证备份
    if backup_count > 0:
        await verify_backups()

    log.info("\n" + "=" * 60)
    log.info("备份完成！")
    log.info(f"凭证已保存到: {CREDS_DIR}")
    log.info("\n现在即使 Redis 重启，凭证也不会丢失！")
    log.info("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
