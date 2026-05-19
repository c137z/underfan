"""
cover_cache.py — 封面本地缓存工具

供三个采集器（feed_watcher / homepage_feeder / popular_feeder）在入库时同步缓存封面。
用 requests 同步下载，不依赖 httpx / asyncio。

不再维护 _index.json，main.py 直接扫描磁盘文件。
"""
import os
import sys
from pathlib import Path
import requests

sys.path.insert(0, os.path.dirname(__file__))
from logger import get_logger

log = get_logger("cover_cache")

BASE_DIR = Path(__file__).parent
COVERS_DIR = BASE_DIR / "covers"
COVERS_DIR.mkdir(exist_ok=True)


def is_cached(bvid: str) -> bool:
    """检查封面是否已缓存（直接查磁盘）"""
    for ext in [".jpg", ".png", ".webp", ".gif"]:
        path = COVERS_DIR / f"{bvid}{ext}"
        if path.exists():
            return True
    return False


def download_cover(bvid: str, cover_url: str) -> bool:
    """下载封面到本地缓存目录
    
    Args:
        bvid: 视频BV号
        cover_url: B站封面URL
    
    Returns:
        bool: 是否成功
    """
    if not cover_url:
        return False
    if is_cached(bvid):
        return True  # 已经缓存过

    # 修复URL格式（B站经常返回 //i0.hdslb.com 或 https: 开头）
    fixed_url = cover_url.strip()
    if fixed_url.startswith("//"):
        fixed_url = "https:" + fixed_url
    elif fixed_url.startswith("https:") and not fixed_url.startswith("https://"):
        fixed_url = "https://" + fixed_url[6:]
    elif fixed_url.startswith("http:") and not fixed_url.startswith("http://"):
        fixed_url = "http://" + fixed_url[5:]

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://www.bilibili.com/",
    }

    try:
        resp = requests.get(fixed_url, headers=headers, timeout=15)
        if resp.status_code != 200:
            log.warning(f"封面下载失败 [{bvid}]: HTTP {resp.status_code}")
            return False

        # 检测文件类型
        ct = resp.headers.get("content-type", "")
        if "png" in ct:
            ext = "png"
        elif "webp" in ct:
            ext = "webp"
        elif "gif" in ct:
            ext = "gif"
        else:
            ext = "jpg"

        fname = f"{bvid}.{ext}"
        path = COVERS_DIR / fname
        path.write_bytes(resp.content)

        log.info(f"📸 封面已缓存 [{bvid}]: {fname}")
        return True

    except requests.RequestException as e:
        log.warning(f"封面下载失败 [{bvid}]: {e}")
        return False
    except Exception as e:
        log.warning(f"封面缓存异常 [{bvid}]: {e}")
        return False
