"""
collector.py — B站收藏夹采集器
从收藏夹API拉视频列表，从视频详情API补充元信息
"""
import json
import os
import sys
import time
import requests

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, os.path.dirname(__file__))
from concurrent.futures import ThreadPoolExecutor, as_completed
from logger import get_logger

log = get_logger("collector")

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


def load_config():
    cfg_path = os.path.join(os.path.dirname(__file__), "config.json")
    with open(cfg_path, "r", encoding="utf-8") as f:
        return json.load(f)


def get_fav_list(cookies, fav_id):
    """拉取收藏夹全部视频，标记封面为未确认(后面enrich时替换为真实封面)"""
    uid = load_config().get("bilibili", {}).get("uid", "")
    headers = {**HEADERS, "Referer": f"https://space.bilibili.com/{uid}/favlist"}
    all_videos = []
    
    for pn in range(1, 20):
        r = requests.get(
            f"https://api.bilibili.com/x/v3/fav/resource/list?media_id={fav_id}&ps=50&pn={pn}&platform=web",
            headers=headers, cookies=cookies, timeout=10
        )
        d = r.json()
        if d.get("code") != 0:
            break
        medias = d.get("data", {}).get("medias", [])
        if not medias:
            break
        for m in medias:
            bvid = m["bvid"]
            if bvid.startswith("BVBV"):
                bvid = bvid[2:]
            all_videos.append({
                "bvid": bvid,
                "title": m.get("title", ""),
                "duration": m.get("duration", 0),
                "cover_url": "",  # enrich时从detail接口拿准确的
                "video_url": f"https://www.bilibili.com/video/{bvid}",
                "author_name": m.get("upper", {}).get("name", ""),
                "author_uid": str(m.get("upper", {}).get("mid", "")),
                "source": "fav",
            })
        time.sleep(0.3)
        if len(medias) < 50:
            break
    
    return all_videos


def get_video_detail(bvid):
    """获取视频详情：分区、简介、字幕"""
    r = requests.get(
        f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
        headers=HEADERS, timeout=10
    )
    d = r.json()
    if d.get("code") != 0:
        return None
    
    v = d["data"]
    sub_list = v.get("subtitle", {}).get("list", [])
    
    pic = v.get("pic", "")
    if pic:
        if pic.startswith("//"):
            pic = "https:" + pic
        elif not pic.startswith("http"):
            pic = "https:" + pic
    
    return {
        "tid": v.get("tid", 0),
        "tname": v.get("tname", ""),
        "desc": (v.get("desc", "") or "")[:500],
        "has_subtitle": len(sub_list) > 0,
        "cover_url": pic,
    }


def enrich_videos(videos):
    """批量补充视频详情（并发版）"""
    count = 0
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = {executor.submit(get_video_detail, v["bvid"]): v for v in videos}
        for future in as_completed(futures):
            v = futures[future]
            try:
                detail = future.result()
                if detail:
                    v.update(detail)
                    count += 1
            except Exception as e:
                log.error(f"补充详情失败 [{v.get('bvid', '?')}]: {e}")
    return count


def collect_favorites(auto_cookies=True, fav_id=None):
    """主函数：采集收藏夹
    
    Args:
        auto_cookies: 是否自动从本地浏览器读取 Cookie（默认 True）
        fav_id: 收藏夹ID，不传则从 config.json 读取
    """
    cfg = load_config()
    bili_cfg = cfg["bilibili"]
    
    # Cookie 获取策略
    cookies = None
    if auto_cookies:
        try:
            from cookie_manager import get_cookies_from_browser, test_bilibili_api
            cookies = get_cookies_from_browser()
            if cookies:
                if not test_bilibili_api(cookies):
                    log.warning("Cookie API 验证失败，回退到配置中的 Cookie")
                    cookies = bili_cfg.get("cookies", {})
            else:
                log.warning("浏览器未找到 Cookie，使用配置中的 Cookie")
                cookies = bili_cfg.get("cookies", {})
        except ImportError:
            log.warning("cookie_manager 未安装，使用配置中的 Cookie")
            cookies = bili_cfg.get("cookies", {})
    else:
        cookies = bili_cfg.get("cookies", {})
    
    if not cookies:
        log.error("没有可用的 Cookie，无法采集")
        return []
    
    if fav_id is None:
        fav_id = bili_cfg["default_fav_id"]
    
    log.info("拉取收藏夹列表...")
    videos = get_fav_list(cookies, fav_id)
    log.info(f"共 {len(videos)} 个视频")
    
    log.info("补充视频详情...")
    enriched = enrich_videos(videos)
    log.info(f"成功补充 {enriched}/{len(videos)}")
    
    return videos


if __name__ == "__main__":
    videos = collect_favorites()
    print(f"\n采集完成: {len(videos)} 个视频")
    
    long_videos = [v for v in videos if v.get("duration", 0) > 600]
    print(f"长视频(>10min): {len(long_videos)}")
    
    with open("_collected.json", "w", encoding="utf-8") as f:
        json.dump(videos, f, ensure_ascii=False, indent=2)
    print("已保存到 _collected.json")
