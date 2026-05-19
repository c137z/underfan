"""
cookie_manager.py — B站 Cookie 自动管理

方案：从本地 Chrome 浏览器直接读取 B站 Cookie
依赖：browser-cookie3（从 Chrome 的 SQLite Cookie 文件读取）
优势：不需要远程调试端口，不需要 Playwright，不需要用户额外操作

用法：
    from cookie_manager import get_cookies, check_cookies_valid
    
    cookies = get_cookies()  # 自动读 Chrome Cookie
    # 返回 requests 兼容的 dict 格式
"""
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

try:
    import browser_cookie3
except ImportError:
    print("[Cookie] browser-cookie3 not installed. Run: pip install browser-cookie3")
    browser_cookie3 = None

# Mozilla (Firefox) 的 jar 加载可能报错，先禁用它
import browser_cookie3 as _bc
# patch: suppress firefox loading errors
_bc.load_mozilla = lambda: []


def get_cookies_from_browser():
    """从本地 Chrome 读取 B站 Cookie，返回 requests 兼容的 dict"""
    if browser_cookie3 is None:
        print("[Cookie] browser-cookie3 未安装，无法读取 Cookie")
        return None

    try:
        # 优先 Chrome，失败则尝试 Edge
        for browser_fn, name in [
            (lambda: browser_cookie3.chrome(domain_name=".bilibili.com"), "Chrome"),
            (lambda: browser_cookie3.edge(domain_name=".bilibili.com"), "Edge"),
            (lambda: browser_cookie3.opera(domain_name=".bilibili.com"), "Opera"),
            (lambda: browser_cookie3.firefox(domain_name=".bilibili.com"), "Firefox"),
        ]:
            try:
                cj = browser_fn()
                cookies_list = list(cj)
                if cookies_list:
                    # 提取关键 cookie
                    cookie_dict = {}
                    for c in cookies_list:
                        cookie_dict[c.name] = c.value
                    
                    # 验证关键字段
                    has_sess = "SESSDATA" in cookie_dict and cookie_dict["SESSDATA"]
                    has_jct = "bili_jct" in cookie_dict and cookie_dict["bili_jct"]
                    
                    if has_sess and has_jct:
                        uid = cookie_dict.get("DedeUserID", "unknown")
                        print(f"[Cookie] ✓ 从 {name} 读取成功 (用户: {uid})")
                        return cookie_dict
                    else:
                        print(f"[Cookie] {name} 有 Cookie 但缺少 SESSDATA/bili_jct")
            except Exception as e:
                # 某些浏览器可能打不开 cookie 文件，正常
                pass
        
        print("[Cookie] ✗ 所有浏览器均未找到 B站 Cookie")
        print("  请确保已在 Chrome/Edge 登录 bilibili.com")
        return None
    except Exception as e:
        print(f"[Cookie] ✗ 读取失败: {e}")
        return None


def check_cookies_valid(cookies_dict):
    """校验 Cookie 是否有效（轻量检测，不发送请求）"""
    if not cookies_dict:
        return False
    required = ["SESSDATA", "bili_jct"]
    for k in required:
        if k not in cookies_dict or not cookies_dict[k]:
            return False
    return True


def format_cookies_for_requests(cookies_dict):
    """把 dict 格式 Cookie 转成 requests 用的 dict（其实一样）"""
    return cookies_dict.copy()


def test_bilibili_api(cookies_dict):
    """用一次轻量 API 调用验证 Cookie 是否真的有效"""
    import requests as req
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://www.bilibili.com/",
    }
    try:
        r = req.get(
            "https://api.bilibili.com/x/web-interface/nav",
            headers=headers,
            cookies=cookies_dict,
            timeout=10,
        )
        data = r.json()
        if data.get("code") == 0:
            uname = data.get("data", {}).get("uname", "?")
            print(f"[Cookie] ✓ API 验证通过, 登录用户: {uname}")
            return True
        else:
            code = data.get("code")
            msg = data.get("message", "")
            print(f"[Cookie] ✗ API 返回 code={code}: {msg}")
            return False
    except Exception as e:
        print(f"[Cookie] ✗ API 验证异常: {e}")
        return False


if __name__ == "__main__":
    print("=" * 50)
    print("B站 Cookie 读取测试")
    print("=" * 50)
    
    cookies = get_cookies_from_browser()
    if cookies:
        print(f"\n读取到 {len(cookies)} 个 Cookie 字段")
        print(f"  SESSDATA: {cookies.get('SESSDATA', '')[:30]}...")
        print(f"  bili_jct: {cookies.get('bili_jct', '')[:20]}...")
        print(f"  DedeUserID: {cookies.get('DedeUserID', '')}")
        
        print("\n验证 API...")
        valid = test_bilibili_api(cookies)
        if valid:
            print("\n✅ Cookie 可用!")
        else:
            print("\n❌ Cookie 无效，请在 Chrome 登录 bilibili.com")
    else:
        print("\n❌ 无法读取 Cookie")
