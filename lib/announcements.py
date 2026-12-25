import json
import os
import math
import re
import time
import threading
import requests
from loguru import logger

# 兼容gevent和flask环境
try:
    import gevent
    _use_gevent = True
except ImportError:
    _use_gevent = False
logger.info(f"使用 {'gevent' if _use_gevent else 'threading'} 进行异步任务调度")

from lib import VER
from lib.config_loader import get_cached_config

# 兼容历史已发布的非标准版本号
_LEGACY_VERSION_MAP = {
    "0.7.51": (0, 7, 5, 1),
}


# 解析预发布版本号后缀
def _parse_prerelease(pre_str):
    if not pre_str or not re.fullmatch(r"[0-9A-Za-z.\-]+", pre_str):
        return None
    tokens = []
    for segment in re.split(r"[.\-]+", pre_str.strip()):
        if not segment:
            continue
        for part in re.findall(r"\d+|[A-Za-z]+", segment):
            if part.isdigit():
                tokens.append((0, int(part)))
            else:
                tokens.append((1, part.lower()))
    return tuple(tokens) if tokens else None


# 解析版本号（支持标准三段式与预发布后缀）
def _parse_version(v):
    if not isinstance(v, str):
        return None
    normalized = v.strip()
    if normalized[:1] in ("v", "V"):
        normalized = normalized[1:]
    if not normalized:
        return None

    if "+" in normalized:
        normalized, build_meta = normalized.split("+", 1)
        if not build_meta or not re.fullmatch(r"[0-9A-Za-z.\-]+", build_meta):
            return None

    core_str, sep, pre_str = normalized.partition("-")
    if sep:
        prerelease = _parse_prerelease(pre_str)
        if prerelease is None:
            return None
        is_stable = 0
    else:
        prerelease = ()
        is_stable = 1

    if not sep and core_str in _LEGACY_VERSION_MAP:
        core_tuple = _LEGACY_VERSION_MAP[core_str]
    elif re.fullmatch(r"\d+(?:\.\d+)*", core_str):
        parts = [int(x) for x in core_str.split(".")]
        while len(parts) < 4:
            parts.append(0)
        core_tuple = tuple(parts)
    else:
        return None

    return (core_tuple, is_stable, prerelease)

def load_config():
    with open('config.json', 'r', encoding='utf-8') as f:
        return json.load(f)

config = load_config()
PICABRIDGE_URL = config.get('PicaBridge_URL')

# GitHub更新检查缓存
_update_cache = {"announcement": None, "fetching": False, "last_check": 0, "channel": None}
_lock = threading.Lock()
CACHE_TTL = 7200  # 缓存2小时


# 获取更新通道配置
def _get_update_channel():
    try:
        cfg = get_cached_config()
    except Exception:
        cfg = config if isinstance(config, dict) else {}
    channel = ((cfg or {}).get("SysConfig") or {}).get("UpdateChannel", "stable")
    if isinstance(channel, str):
        normalized = channel.strip().lower()
        if normalized in ("stable", "beta"):
            return normalized
    return "stable"


def _spawn(func):
    if _use_gevent:
        gevent.spawn(func)
    else:
        threading.Thread(target=func, daemon=True).start()

# 后台获取GitHub最新版本并写入缓存
def _fetch_github_update():
    channel = _get_update_channel()
    current_parsed = _parse_version(VER)
    try:
        if current_parsed is None:
            logger.warning(f"当前版本号格式无效，跳过更新检测: {VER}")
            return

        resp = requests.get(
            "https://api.github.com/repos/Reiyy/PicaBridge/releases",
            timeout=5
        )
        if resp.status_code == 200:
            releases = resp.json()
            if not isinstance(releases, list):
                return

            best_release = None
            for data in releases:
                if not isinstance(data, dict) or data.get("draft"):
                    continue
                logger.debug(f"GitHub发布数据: {data}")
                tag = (data.get("tag_name") or "").strip()
                latest_ver = tag[1:] if tag[:1] in ("v", "V") else tag
                latest_parsed = _parse_version(latest_ver)
                if latest_parsed is None:
                    continue

                is_prerelease = bool(data.get("prerelease")) or (latest_parsed[1] == 0)
                if channel == "stable" and is_prerelease:
                    continue

                if best_release is None or latest_parsed > best_release[0]:
                    best_release = (latest_parsed, latest_ver, is_prerelease, data)

            if best_release and best_release[0] > current_parsed:
                _, latest_ver, is_prerelease, data = best_release
                body = data.get("body") or "暂无发布说明。"
                ver_label = "测试版" if is_prerelease else "新版本"
                logger.info(f"发现{ver_label}: {latest_ver} (当前版本: {VER}, 通道: {channel})")
                announcement = {
                    "id": f"update_{latest_ver}",
                    "title": f"发现新测试版! v{latest_ver}" if is_prerelease else f"发现新版本! v{latest_ver}",
                    "content": f"哔咔桥PicaBridge有{'新测试版' if is_prerelease else '新版本'}可用！\n版本号：v{latest_ver}\n\n发布说明:\n{body}",
                    "thumb": "img/2024/10/08/48d9b9a733185.png"
                }
                with _lock:
                    _update_cache["announcement"] = announcement
                    _update_cache["channel"] = channel
            else:
                # 无可用更新，标记缓存避免重复检查
                with _lock:
                    _update_cache["announcement"] = False
                    _update_cache["channel"] = channel
    except Exception:
        logger.warning("检查GitHub更新时出错")
    finally:
        with _lock:
            _update_cache["fetching"] = False
            _update_cache["last_check"] = time.time()

# 公告信息
def get_announcements(page):
    # 获取所有公告
    announcements = config.get("announcements", {})
    current_channel = _get_update_channel()
    # 从缓存读取GitHub更新公告，缓存为空、过期或通道变更时使用后台异步加载
    with _lock:
        update_announcement = _update_cache["announcement"]
        cached_channel = _update_cache.get("channel")
        channel_changed = cached_channel is not None and cached_channel != current_channel
        cache_expired = time.time() - _update_cache["last_check"] > CACHE_TTL
        need_fetch = (update_announcement is None or cache_expired or channel_changed) and not _update_cache["fetching"]
        if need_fetch:
            _update_cache["fetching"] = True
    if update_announcement and not channel_changed:
        announcements = {"github_update": update_announcement, **announcements}
    if need_fetch:
        _spawn(_fetch_github_update)
    total = len(announcements) # 总公告数
    limit = 5 # 分页限制
    pages = math.ceil(total / limit) # 总页数

    # 分页
    start = (page - 1) * limit
    end = start + limit
    paginated_announcements = list(announcements.values())[start:end] # 获取当前页的公告

    # 格式化公告信息
    formatted_announcements = []
    for announcement in paginated_announcements:
        thumb_path = announcement.get("thumb", "")
        original_name = os.path.basename(thumb_path)  # 从路径中提取文件名

        formatted_announcement = {
            "_id": announcement.get("id", ""),
            "title": announcement.get("title", ""),
            "content": announcement.get("content", ""),
            "thumb": {
                "originalName": original_name,
                "path": thumb_path,
                "fileServer": PICABRIDGE_URL
            }
        }
        formatted_announcements.append(formatted_announcement)

    # 返回公告信息
    return {
        "code": 200,
        "message": "success",
        "data": {
            "announcements": {
                "docs": formatted_announcements,
                "total": total,
                "limit": limit,
                "page": str(page),
                "pages": pages
            }
        }
    }