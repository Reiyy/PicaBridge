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


# 重定向缩略图
def redirect_thumbnail(arcid):
    if not isinstance(arcid, str) or not _VALID_ARCID_RE.fullmatch(arcid):
        return jsonify({"code": 400, "message": "Invalid archive ID"}), 400
    try:
        lanraragi_thumbnail_url = f"{LRR_URL}/api/archives/{arcid}/thumbnail"
        return redirect(lanraragi_thumbnail_url, code=302)
    except Exception:
        return jsonify({"code": 500, "message": "Internal Server Error"}), 500


# 搜索漫画
def search_comic(keyword, sort, categories, page=1, user_id=None):
    config = load_config()
    page = max(int(page or 1), 1)
    start = (page - 1) * 20

    # 排序方式
    if sort == "da":
        sortby = "date_added"
        order = "asc"
    else:
        sortby = "date_added"
        order = "desc"

    is_sfw = ModeSwitch.GetMode(user_id) == "sfw"
    params = {
        "start": start,
        "sortby": sortby,
        "order": order,
    }

    has_valid_sfw_category = False
    if categories:
        categories_key = "SFW_categories" if is_sfw else "categories"
        category_name = categories[0]  # lrr搜索api目前只支持单分类
        category_cfg = find_category_config(config.get(categories_key, {}), category_name)
        lrr_id = category_cfg.get('lrr_id') if category_cfg else None
        if lrr_id and lrr_id != "null":
            params["category"] = lrr_id
            if is_sfw:
                has_valid_sfw_category = True

    filter_parts = []
    if is_sfw and not has_valid_sfw_category:
        filter_parts.append("无H$")
    if keyword:
        filter_parts.append(f"*{keyword}")
    if filter_parts:
        params["filter"] = ", ".join(filter_parts)

    lanraragi_data = api.search_archives(params)
    if not isinstance(lanraragi_data, dict) or "data" not in lanraragi_data:
        return jsonify({"code": 502, "message": "Failed to fetch search results from LANraragi"}), 502

    raw_comics = lanraragi_data["data"]
    arcids = [c.get("arcid") for c in raw_comics if c.get("arcid")]
    comics_map = db.get_comics_info_batch(arcids)
    missing = [c for c in raw_comics if c.get("arcid") and c["arcid"] not in comics_map]
    if missing:
        db.sync_comics_metadata_batch(missing)
        comics_map.update(db.get_comics_info_batch([c["arcid"] for c in missing]))

    comics_data = []
    for comic in raw_comics:
        comic_id = comic["arcid"]
        comic_data = comics_map.get(comic_id) or {}
        comics_data.append({
            "_id": comic_id,
            "title": comic_data.get("title") or comic.get("title", "未知标题"),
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
