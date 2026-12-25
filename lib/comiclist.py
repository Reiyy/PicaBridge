import math
import json
import re

from flask import jsonify, redirect

import lib.db as db
import lib.api as api
import lib.ModeSwitch as ModeSwitch
from lib.comic_utils import find_category_config
from lib.config_loader import get_cached_config

_VALID_ARCID_RE = re.compile(r'^[A-Za-z0-9_-]{1,128}$')


def load_config():
    return get_cached_config()


config = load_config()
LRR_URL = (config.get('lrr_Api') or '').rstrip('/')
PICABRIDGE_URL = config.get('PicaBridge_URL')


def _parse_json_list(value, default):
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return parsed
        except (json.JSONDecodeError, TypeError):
            return list(default)
    elif isinstance(value, list):
        return value
    return list(default)


def _sync_and_fetch_comics_map(raw_comics):
    arcids = [c.get("arcid") for c in raw_comics if c.get("arcid")]
    comics_map = db.get_comics_info_batch(arcids)
    missing = [c for c in raw_comics if c.get("arcid") and c["arcid"] not in comics_map]
    if missing:
        db.sync_comics_metadata_batch(missing)
        comics_map.update(db.get_comics_info_batch([c["arcid"] for c in missing]))
    return comics_map


def redirect_thumbnail(arcid):
    if not isinstance(arcid, str) or not _VALID_ARCID_RE.fullmatch(arcid):
        return jsonify({"code": 400, "message": "Invalid archive ID"}), 400
    try:
        lanraragi_thumbnail_url = f"{LRR_URL}/api/archives/{arcid}/thumbnail"
        return redirect(lanraragi_thumbnail_url, code=302)
    except Exception:
        return jsonify({"code": 500, "message": "Internal Server Error"}), 500


# 获取漫画数据
def get_comics_data(user_id, page, s=None, c=None, t=None, a=None):
    config = load_config()
    page = max(int(page or 1), 1)
    start = (page - 1) * 20

    # 排序方式
    if s == "dd":
        sortby = "date_added"
        order = "desc"
    elif s == "da":
        sortby = "date_added"
        order = "asc"
    else:
        sortby = None
        order = None

    is_sfw = ModeSwitch.GetMode(user_id) == "sfw"
    params = {"start": start}
    if sortby:
        params["sortby"] = sortby
        params["order"] = order

    has_valid_sfw_category = False
    filter_parts = []

    if c:
        categories_key = "SFW_categories" if is_sfw else "categories"
        categories_map = config.get(categories_key, {})
        category_cfg = find_category_config(categories_map, c)
        if not category_cfg:
            return jsonify({
                "code": 200,
                "message": "success",
                "data": {
                    "comics": {
                        "docs": [],
                        "total": 0,
                        "limit": 20,
                        "page": page,
                        "pages": 0
                    }
                }
            }), 200
        category_id = category_cfg.get("lrr_id")
        if category_id and category_id != "null":
            params["category"] = category_id
            if is_sfw:
                has_valid_sfw_category = True
    elif t is not None:
        tag_query = t
        if tag_query.startswith("女:"):
            tag_query = "女性:" + tag_query[2:]
        elif tag_query.startswith("男:"):
            tag_query = "男性:" + tag_query[2:]
        filter_parts.append(f"{tag_query}$")
    elif a is not None:
        filter_parts.append(f"{a}$")

    if is_sfw and not has_valid_sfw_category:
        filter_parts.insert(0, "无H$")

    if filter_parts:
        params["filter"] = ", ".join(filter_parts)

    lanraragi_data = api.search_archives(params)
    if not isinstance(lanraragi_data, dict) or "data" not in lanraragi_data:
        return jsonify({"code": 502, "message": "Failed to fetch archives from LANraragi"}), 502

    raw_comics = lanraragi_data["data"]
    comics_map = _sync_and_fetch_comics_map(raw_comics)

    comics_data = []
    for comic in raw_comics:
        comic_id = comic["arcid"]
        comic_data = comics_map.get(comic_id) or {}
        comics_data.append({
            "_id": comic_id,
            "title": comic_data.get("title") or comic.get("title"),
            "author": comic_data.get("author", ""),
            "totalViews": comic_data.get("viewsCount", 0),
            "totalLikes": comic_data.get("likesCount"),
            "pagesCount": comic.get("pagecount"),
            "epsCount": comic_data.get("epsCount", 1),
            "finished": bool(comic_data.get("finished", True)),
            "categories": _parse_json_list(comic_data.get("categories"), ["未知分类"]),
            "thumb": {
                "originalName": f"{comic_id}.jpg",
                "path": f"thumbnail/{comic_id}",
                "fileServer": PICABRIDGE_URL
            },
            "id": comic_id,
            "likesCount": comic_data.get("likesCount", 0)
        })

    # 处理分页
    total = lanraragi_data.get("recordsFiltered", 0)
    limit = 20
    pages = math.ceil(total / limit) if total > 0 else 0

    return jsonify({
        "code": 200,
        "message": "success",
        "data": {
            "comics": {
                "docs": comics_data,
                "total": total,
                "limit": limit,
                "page": page,
                "pages": pages
            }
        }
    }), 200


# 获取随机漫画数据
def get_random_comics(user_id):
    params = {"count": 20}
    if ModeSwitch.GetMode(user_id) == "sfw":
        params["filter"] = "无H$"

    lanraragi_data = api.search_random_archives(params)
    if not isinstance(lanraragi_data, dict) or "data" not in lanraragi_data:
        return jsonify({"code": 502, "message": "Failed to fetch random archives from LANraragi"}), 502

    raw_comics = lanraragi_data["data"]
    comics_map = _sync_and_fetch_comics_map(raw_comics)

    comics_data = []
    for comic in raw_comics:
        comic_id = comic["arcid"]
        comic_data = comics_map.get(comic_id) or {}
        comics_data.append({
            "_id": comic_id,
            "title": comic_data.get("title") or comic.get("title"),
            "author": comic_data.get("author", ""),
            "totalViews": comic_data.get("viewsCount", 0),
            "totalLikes": comic_data.get("likesCount"),
            "pagesCount": comic.get("pagecount"),
            "epsCount": comic_data.get("epsCount", 1),
            "finished": bool(comic_data.get("finished", True)),
            "categories": _parse_json_list(comic_data.get("categories"), ["未知分类"]),
            "thumb": {
                "originalName": f"{comic_id}.jpg",
                "path": f"thumbnail/{comic_id}",
                "fileServer": PICABRIDGE_URL
            },
            "id": comic_id,
            "likesCount": comic_data.get("likesCount", 0)
        })

    return jsonify({
        "code": 200,
        "message": "success",
        "data": {
            "comics": comics_data,
        }
    }), 200


# 获取漫画关联推荐
def get_recommendation_comics(comic_id, user_id=None):
    sfw_only = (ModeSwitch.GetMode(user_id) == "sfw") if user_id else False
    recommend_ids = db.get_recommend_comics(comic_id, 10, sfw_only=sfw_only)
    comics_map = db.get_comics_info_batch(recommend_ids)

    comics_data = []
    for rid in recommend_ids:
        comic_info = comics_map.get(rid)
        if not comic_info:
            continue

        categories = _parse_json_list(comic_info.get("categories"), ["未知分类"])
        if not categories:
            categories = ["未知分类"]

        comics_data.append({
            "_id": rid,
            "title": comic_info.get("title", "未知标题"),
            "author": comic_info.get("author", "未知作者"),
            "pagesCount": comic_info.get("pagesCount"),
            "epsCount": comic_info.get("epsCount", 1),
            "finished": bool(comic_info.get("finished", True)),
            "categories": categories,
            "thumb": {
                "originalName": f"{rid}.jpg",
                "path": f"thumbnail/{rid}",
                "fileServer": PICABRIDGE_URL
            },
            "likesCount": comic_info.get("likesCount", 0)
        })

    return jsonify({
        "code": 200,
        "message": "success",
        "data": {
            "comics": comics_data
        }
    }), 200


# 获取用户漫画推荐
def get_collections_comics(user_id):
    sfw_only = (ModeSwitch.GetMode(user_id) == "sfw") if user_id else False
    recommend_ids = db.get_user_recommend_comics(user_id, 4, sfw_only=sfw_only)
    comics_map = db.get_comics_info_batch(recommend_ids)

    comics_data = []
    for rid in recommend_ids:
        comic_info = comics_map.get(rid)
        if not comic_info:
            continue

        categories = _parse_json_list(comic_info.get("categories"), ["未知分类"])
        if not categories:
            categories = ["未知分类"]
        tags = _parse_json_list(comic_info.get("tags"), ["无标签"])

        comics_data.append({
            "_id": rid,
            "title": comic_info.get("title", "未知标题"),
            "author": comic_info.get("author", "未知作者"),
            "pagesCount": comic_info.get("pagesCount"),
            "epsCount": comic_info.get("epsCount", 1),
            "finished": bool(comic_info.get("finished", True)),
            "categories": categories,
            "tags": tags,
            "thumb": {
                "originalName": f"{rid}.jpg",
                "path": f"thumbnail/{rid}",
                "fileServer": PICABRIDGE_URL
            },
            "totalViews": comic_info.get("viewsCount", 0),
            "totalLikes": comic_info.get("likesCount", 0),
        })

    return jsonify({
        "code": 200,
        "message": "success",
        "data": {
            "collections": [
                {
                    "title": "本子妹推荐",
                    "comics": comics_data
                }
            ]
        }
    }), 200