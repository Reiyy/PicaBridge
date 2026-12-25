import json
import threading
import time

from flask import jsonify

import lib.db as db
import lib.api as api
import lib.ModeSwitch as ModeSwitch
from lib.comic_utils import format_avatar, is_sfw_comic
from lib.config_loader import get_cached_config

LEADERBOARD_CACHE_TTL = 60
VALID_LEADERBOARD_TYPES = ("H24", "D7", "D30")
_lb_cache_lock = threading.Lock()
_lb_cache = {}


def clear_leaderboard_cache():
    with _lb_cache_lock:
        _lb_cache.clear()


def _get_cached_leaderboard(key):
    now = time.monotonic()
    with _lb_cache_lock:
        entry = _lb_cache.get(key)
        if entry is not None:
            if now < entry[1]:
                return entry[0]
            _lb_cache.pop(key, None)
    return None


def _set_cached_leaderboard(key, payload):
    with _lb_cache_lock:
        _lb_cache[key] = (payload, time.monotonic() + LEADERBOARD_CACHE_TTL)


def load_config():
    return get_cached_config()


config = load_config()
LRR_URL = config.get('lrr_Api')
PICABRIDGE_URL = config.get('PicaBridge_URL')


def _count_recent_views(viewed_at, threshold_timestamp):
    count = 0
    for ts in viewed_at:
        try:
            if int(ts) > threshold_timestamp:
                count += 1
        except (TypeError, ValueError):
            continue
    return count


# 获取排行榜
def get_comic_leaderboard(tt, user_id=None):
    if tt not in VALID_LEADERBOARD_TYPES:
        return jsonify({"code": 400, "message": "Invalid leaderboard type"}), 400

    is_sfw = (ModeSwitch.GetMode(user_id) == "sfw") if user_id else False
    cache_key = ("comic", tt, is_sfw)
    cached_payload = _get_cached_leaderboard(cache_key)
    if cached_payload is not None:
        return jsonify(cached_payload), 200

    lanraragi_data = api.get_all_archives()  # 获取所有漫画元数据

    if lanraragi_data is None:
        return jsonify({"code": 500, "message": "Failed to fetch archives."}), 500

    # 检查返回的数据是否是列表
    if isinstance(lanraragi_data, list):
        comics_list = lanraragi_data
    else:
        return jsonify({"code": 500, "message": "Invalid data format."}), 500

    cfg = load_config() or {} if is_sfw else {}
    lrr_tags_map = {}
    comic_ids = []
    for comic in comics_list:
        arcid = comic.get("arcid")
        if not arcid:
            continue
        if is_sfw:
            raw_tags = comic.get("tags")
            if raw_tags is not None:
                lrr_tags_map[arcid] = raw_tags
                if not is_sfw_comic(raw_tags, config=cfg):
                    continue
        comic_ids.append(arcid)

    comics_map = db.get_comics_info_batch(comic_ids, include_viewed_at=(tt in ('H24', 'D7')))

    leaderboard_data = {}
    current_timestamp = int(time.time())

    # 为兼容旧版 App 写死的榜单词条，D30 对应历史总计，D7 对应近30天，H24 对应近7天
    for comic_id in comic_ids:
        comic_info = comics_map.get(comic_id)
        if comic_info is None:
            continue
        if is_sfw and comic_id not in lrr_tags_map:
            if not is_sfw_comic(comic_info.get("tags"), comic_info.get("categories"), config=cfg):
                continue

        if tt == 'D30':
            leaderboard_data[comic_id] = comic_info.get("viewsCount") or 0
        elif tt == 'H24' or tt == 'D7':
            viewed_at = comic_info.get("viewed_at") or []
            if isinstance(viewed_at, str):
                try:
                    viewed_at = json.loads(viewed_at)
                except (json.JSONDecodeError, TypeError):
                    viewed_at = []
            if not isinstance(viewed_at, list):
                viewed_at = []

            if tt == 'H24':
                threshold_timestamp = current_timestamp - (7 * 24 * 60 * 60)
            else:
                threshold_timestamp = current_timestamp - (30 * 24 * 60 * 60)

            count = _count_recent_views(viewed_at, threshold_timestamp)
            leaderboard_data[comic_id] = count

    # 按访问量降序排序并过滤访问量为0的漫画
    sorted_leaderboard = sorted(
        ((comic_id, count) for comic_id, count in leaderboard_data.items() if count > 0),
        key=lambda x: x[1],
        reverse=True
    )[:40]

    # 组装返回数据
    comics_data = []
    for comic_id, count in sorted_leaderboard:
        comic_info = comics_map.get(comic_id)
        if comic_info is None:
            continue

        categories = comic_info.get("categories")
        if isinstance(categories, str):
            try:
                categories = json.loads(categories)
            except (json.JSONDecodeError, TypeError):
                categories = ["未知分类"]
        elif not categories:
            categories = ["未知分类"]

        comics_data.append({
            "_id": comic_id,
            "title": comic_info.get("title", "未知标题"),
            "author": comic_info.get("author", "未知作者"),
            "totalViews": comic_info.get("viewsCount", 0),
            "totalLikes": comic_info.get("likesCount"),
            "pagesCount": comic_info.get("pagesCount"),
            "epsCount": comic_info.get("epsCount", 1),
            "finished": bool(comic_info.get("finished", True)),
            "categories": categories,
            "thumb": {
                "originalName": f"{comic_id}.jpg",
                "path": f"thumbnail/{comic_id}",
                "fileServer": PICABRIDGE_URL
            },
            "viewsCount": comic_info.get("viewsCount", 0),
            "leaderboardCount": count
        })

    payload = {
        "code": 200,
        "message": "success",
        "data": {
            "comics": comics_data,
        }
    }
    _set_cached_leaderboard(cache_key, payload)
    return jsonify(payload), 200


# 获取用户排行榜
def get_knight_leaderboard():
    cache_key = ("knight",)
    cached_payload = _get_cached_leaderboard(cache_key)
    if cached_payload is not None:
        return jsonify(cached_payload), 200

    # 请求一次API以获取库中漫画总数作为comics_uploaded数据
    search_data = api.search_archives({"start": 0})
    comics_uploaded = search_data.get("recordsTotal", 0) if isinstance(search_data, dict) else 0

    top_users = db.get_top_users_by_exp(50)
    user_data = []
    for user_info in top_users:
        raw_chars = user_info.get("characters")
        if isinstance(raw_chars, str):
            try:
                characters = json.loads(raw_chars)
            except (json.JSONDecodeError, TypeError):
                characters = []
        elif isinstance(raw_chars, list):
            characters = raw_chars
        else:
            characters = []

        user_data.append({
            "_id": user_info.get("id"),
            "gender": user_info.get("gender"),
            "name": user_info.get("name"),
            "slogan": user_info.get("description"),
            "title": user_info.get("title"),
            "verified": bool(user_info.get("verified", False)),
            "exp": user_info.get("exp"),
            "level": user_info.get("level"),
            "characters": characters,
            "role": user_info.get("role"),
            "avatar": format_avatar(user_info.get("avatar"), PICABRIDGE_URL),
            "comicsUploaded": comics_uploaded,
            "character": user_info.get("frame")
        })

    payload = {
        "code": 200,
        "message": "success",
        "data": {
            "users": user_data
        }
    }
    _set_cached_leaderboard(cache_key, payload)
    return jsonify(payload), 200
