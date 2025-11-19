#!/usr/bin/env python3
"""
凭证修复脚本
用于批量修复所有凭证，确保它们包含正确的 client_id 和 client_secret
"""
import asyncio
import sys
import os

# 添加项目路径
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.storage_adapter import get_storage_adapter
from log import log

# 正确的 OAuth Client ID 和 Secret（从环境变量中获取）
CORRECT_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
CORRECT_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "")


async def fix_all_credentials():
    """修复所有凭证，确保包含正确的 client_id 和 client_secret"""
    try:
        # 获取存储适配器
        storage_adapter = await get_storage_adapter()

        # 获取所有凭证
        all_credentials = await storage_adapter.list_credentials()

        log.info(f"开始修复 {len(all_credentials)} 个凭证...")

        fixed_count = 0
        error_count = 0

        for credential_name in all_credentials:
            try:
                # 读取凭证数据
                cred_data = await storage_adapter.get_credential(credential_name)
                if not cred_data:
                    log.warning(f"无法加载凭证: {credential_name}")
                    error_count += 1
                    continue

                # 检查并修复 client_id 和 client_secret
                needs_fix = False

                if cred_data.get('client_id') != CORRECT_CLIENT_ID:
                    log.info(f"修复 {credential_name} 的 client_id")
                    cred_data['client_id'] = CORRECT_CLIENT_ID
                    needs_fix = True

                if cred_data.get('client_secret') != CORRECT_CLIENT_SECRET:
                    log.info(f"修复 {credential_name} 的 client_secret")
                    cred_data['client_secret'] = CORRECT_CLIENT_SECRET
                    needs_fix = True

                # 确保 token_uri 正确
                if cred_data.get('token_uri') != 'https://oauth2.googleapis.com/token':
                    log.info(f"修复 {credential_name} 的 token_uri")
                    cred_data['token_uri'] = 'https://oauth2.googleapis.com/token'
                    needs_fix = True

                # 如果需要修复，保存回存储
                if needs_fix:
                    success = await storage_adapter.store_credential(credential_name, cred_data)
                    if success:
                        log.info(f"✅ 成功修复凭证: {credential_name}")
                        fixed_count += 1
                    else:
                        log.error(f"❌ 保存凭证失败: {credential_name}")
                        error_count += 1
                else:
                    log.debug(f"凭证无需修复: {credential_name}")

            except Exception as e:
                log.error(f"修复凭证 {credential_name} 时出错: {e}")
                error_count += 1

        log.info("=" * 60)
        log.info(f"凭证修复完成!")
        log.info(f"总计: {len(all_credentials)} 个凭证")
        log.info(f"已修复: {fixed_count} 个")
        log.info(f"错误: {error_count} 个")
        log.info("=" * 60)

        return fixed_count, error_count

    except Exception as e:
        log.error(f"修复凭证时发生错误: {e}")
        import traceback
        traceback.print_exc()
        return 0, 1


async def reset_failed_credentials():
    """重置所有失败凭证的状态"""
    try:
        storage_adapter = await get_storage_adapter()
        all_credentials = await storage_adapter.list_credentials()

        log.info(f"开始重置 {len(all_credentials)} 个凭证的失败状态...")

        reset_count = 0

        for credential_name in all_credentials:
            try:
                # 重置凭证状态
                await storage_adapter.update_credential_state(
                    credential_name,
                    {
                        "test_failed": False,
                        "error_codes": [],
                        "last_failure": None,
                        "restored_at": None
                    }
                )
                reset_count += 1
                log.debug(f"重置凭证状态: {credential_name}")

            except Exception as e:
                log.error(f"重置凭证状态失败 {credential_name}: {e}")

        log.info(f"✅ 成功重置 {reset_count}/{len(all_credentials)} 个凭证的状态")
        return reset_count

    except Exception as e:
        log.error(f"重置凭证状态时发生错误: {e}")
        return 0


async def main():
    """主函数"""
    log.info("=" * 60)
    log.info("开始执行凭证修复流程")
    log.info("=" * 60)

    # 步骤1: 修复凭证数据
    log.info("\n步骤 1/2: 修复凭证数据...")
    fixed_count, error_count = await fix_all_credentials()

    # 步骤2: 重置失败状态
    log.info("\n步骤 2/2: 重置失败状态...")
    reset_count = await reset_failed_credentials()

    log.info("\n" + "=" * 60)
    log.info("凭证修复流程完成!")
    log.info(f"修复数据: {fixed_count} 个")
    log.info(f"重置状态: {reset_count} 个")
    log.info(f"错误: {error_count} 个")
    log.info("=" * 60)
    log.info("\n请重启服务以使更改生效:")
    log.info("  docker restart gcli2api")


if __name__ == "__main__":
    asyncio.run(main())
