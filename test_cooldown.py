#!/usr/bin/env python3
"""
测试脚本：验证冷却时间解析功能
"""
import sys
import re
from typing import Optional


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
            return float(total_seconds)

        return None

    except Exception as e:
        print(f"解析冷却时间失败: {text} - {e}")
        return None


def test_parse_cooldown():
    """测试冷却时间解析函数"""

    test_cases = [
        # (输入文本, 期望输出秒数)
        ("after 14h05m45s", 14*3600 + 5*60 + 45),  # 50745秒
        ("after 2h30m", 2*3600 + 30*60),            # 9000秒
        ("after 45m", 45*60),                        # 2700秒
        ("after 30s", 30),                           # 30秒
        ("after 1h", 3600),                          # 3600秒
        ("Rate limit exceeded. Please try again after 10h15m30s", 10*3600 + 15*60 + 30),
        ("Error: quota exceeded, retry after 5h", 5*3600),
        ("Please wait after 1m30s", 1*60 + 30),
        ("No time info", None),                      # 无法解析
        ("", None),                                  # 空字符串
    ]

    print("=" * 60)
    print("冷却时间解析功能测试")
    print("=" * 60)

    passed = 0
    failed = 0

    for text, expected in test_cases:
        result = parse_cooldown_duration(text)
        status = "✅ PASS" if result == expected else "❌ FAIL"

        if result == expected:
            passed += 1
        else:
            failed += 1

        print(f"\n{status}")
        print(f"  输入: {text!r}")
        print(f"  期望: {expected}秒")
        print(f"  实际: {result}秒")

        if result and result > 0:
            hours = int(result // 3600)
            minutes = int((result % 3600) // 60)
            seconds = int(result % 60)
            print(f"  格式: {hours}h{minutes:02d}m{seconds:02d}s")

    print("\n" + "=" * 60)
    print(f"测试结果: {passed} 通过, {failed} 失败")
    print("=" * 60)

    return failed == 0


if __name__ == "__main__":
    success = test_parse_cooldown()
    sys.exit(0 if success else 1)
