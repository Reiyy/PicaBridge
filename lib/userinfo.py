import math
import json
import os
import base64
import binascii
import secrets
import string
from urllib.parse import urlparse

from flask import jsonify
from datetime import datetime

import lib.db as db
from lib.comic_utils import format_avatar
from lib.config_loader import get_cached_config


def load_config():
    return get_cached_config()


config = load_config()
PICABRIDGE_URL = config.get('PicaBridge_URL')


# 用户信息
def user_info(user_id):
    user_data = db.get_user_info(user_id)
    if not user_data:
        return jsonify({"code": 404, "message": "User not found"}), 404

    last_punch_in_timestamp = db.get_users_isPunched(user_id) or 0
    today = datetime.now().date()
    is_punched = datetime.fromtimestamp(last_punch_in_timestamp).date() == today if last_punch_in_timestamp else False

    raw_chars = user_data.get("characters")
    if isinstance(raw_chars, str):
        try:
            characters = json.loads(raw_chars)
        except (json.JSONDecodeError, TypeError):
            characters = []
    elif isinstance(raw_chars, list):
        characters = raw_chars
    else:
        characters = []

    birthday = user_data.get("birthday")
    createdate = user_data.get("createdate")

    formatted_info = {
        "_id": user_data.get("id"),
        "birthday": birthday.strftime('%Y-%m-%dT00:00:00.000Z') if birthday else "",
        "email": user_data.get("email"),
        "gender": user_data.get("gender"),
        "name": user_data.get("name"),
        "slogan": user_data.get("description"),
        "title": user_data.get("title"),
        "verified": user_data.get("verified") == 1,
        "exp": user_data.get("exp"),
        "level": user_data.get("level"),
        "characters": characters if isinstance(characters, list) else [],
        "created_at": createdate.isoformat() + 'Z' if createdate else "",
        "avatar": format_avatar(user_data.get("avatar"), PICABRIDGE_URL),
        "isPunched": is_punched
    }

    return jsonify({
        "code": 200,
        "message": "success",
        "data": {
            "user": formatted_info
        }
    }), 200


# 用户资料
def get_user_profile(user_id):
    user_data_row = db.get_user_info(user_id)

    if not user_data_row:
        return jsonify({"code": 404, "message": "User not found"}), 404

    user_data = {
        "_id": user_id,
        "gender": user_data_row.get("gender"),
        "name": user_data_row.get("name"),
        "slogan": user_data_row.get("description"),
        "title": user_data_row.get("title"),
        "verified": bool(user_data_row.get("verified", False)),
        "exp": user_data_row.get("exp"),
        "level": user_data_row.get("level"),
        "avatar": format_avatar(user_data_row.get("avatar"), PICABRIDGE_URL),
        "character": user_data_row.get("frame")
    }

    return jsonify({
        "code": 200,
        "message": "success",
        "data": {
            "user": user_data
        }
    }), 200


# 收藏漫画列表
def get_favourite_comics(user_id, page, s):
    user_data = db.get_user_info(user_id)
    if not user_data:
        return jsonify({"code": 404, "message": "User not found"}), 404

    raw_favourite = user_data.get("favourite")
    if isinstance(raw_favourite, str):
        try:
            favourite = json.loads(raw_favourite)
        except (json.JSONDecodeError, TypeError):
            favourite = {}
    elif isinstance(raw_favourite, dict):
        favourite = raw_favourite
    else:
        favourite = {}

    if not isinstance(favourite, dict):
        favourite = {}

    # 根据排序标记排序,dd从新到旧，da从旧到新
    reverse_order = True if s == "dd" else False
    sorted_favourite = sorted(
        favourite.items(),
        key=lambda x: x[1] if isinstance(x[1], (int, float)) else 0,
        reverse=reverse_order
    )

    comictotal = len(sorted_favourite)
    comics_data = []

    limit = 20
    page = max(int(page or 1), 1)
    start = (page - 1) * limit
    end = start + limit

    paged_favourite = sorted_favourite[start:end]
    comics_map = db.get_comics_info_batch([comic_id for comic_id, _ in paged_favourite])

    for comic_id, _ in paged_favourite:
        comic_data = comics_map.get(comic_id) or {}
        raw_cats = comic_data.get("categories")
        if isinstance(raw_cats, str):
            try:
                categories = json.loads(raw_cats)
            except (json.JSONDecodeError, TypeError):
                categories = ["未知分类"]
        elif isinstance(raw_cats, list):
            categories = raw_cats
        else:
            categories = ["未知分类"]

        comics_data.append({
            "_id": comic_id,
            "title": comic_data.get("title"),
            "author": comic_data.get("author"),
            "totalViews": comic_data.get("viewsCount"),
            "totalLikes": comic_data.get("likesCount"),
            "pagesCount": comic_data.get("pagesCount"),
            "epsCount": comic_data.get("epsCount"),
            "finished": bool(comic_data.get("finished")),
            "categories": categories,
            "thumb": {
                "originalName": f"{comic_id}.jpg",
                "path": f"thumbnail/{comic_id}",
                "fileServer": PICABRIDGE_URL
            },
            "likesCount": comic_data.get("likesCount")
        })

    total = comictotal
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


# 设置用户简介
def set_user_description(user_id, json_data):
    text = json_data.get("slogan", "")
    if db.write_user_description(user_id, text):
        return {"code": 200, "message": "success"}
    return {"code": 500, "message": "Failed to update description."}


# 签到
def punch_in(user_id):
    now = datetime.now()
    today = now.date()
    today_start_ts = int(datetime(today.year, today.month, today.day).timestamp())
    now_ts = int(now.timestamp())

    status = db.punch_in_user_atomic(user_id, today_start_ts, now_ts)
    if status == "not_found":
        return jsonify({"code": 404, "message": "User not found"}), 404

    if status == "punched":
        current_date = today.strftime("%Y-%m-%d")
        return jsonify({
            "code": 200,
            "message": "success",
            "data": {
                "res": {
                    "status": "ok",
                    "punchInLastDay": current_date
                }
            }
        }), 200

    if status == "already":
        return jsonify({"code": 200, "message": "Already punched in today."}), 200

    return jsonify({"code": 500, "message": "Failed to punch in."}), 500


# 上传头像
MAX_AVATAR_SIZE = 2 * 1024 * 1024  # 2MB
MAX_AVATAR_B64_LEN = ((MAX_AVATAR_SIZE + 2) // 3) * 4 + 4096
ALLOWED_IMAGE_SIGNATURES = [
    (b'\xff\xd8\xff', '.jpg'),         # JPEG
    (b'\x89PNG\r\n\x1a\n', '.png'),   # PNG
    (b'GIF87a', '.gif'),               # GIF87a
    (b'GIF89a', '.gif'),               # GIF89a
    (b'RIFF', '.webp'),                # WebP (RIFF....WEBP)
]


def _detect_image_extension(binary_data):
    for sig, ext in ALLOWED_IMAGE_SIGNATURES:
        if binary_data.startswith(sig):
            if sig == b'RIFF' and binary_data[8:12] != b'WEBP':
                return None
            return ext
    return None


def upload_avatar(user_id, picdata):
    if not isinstance(picdata, str):
        return {"code": 400, "message": "头像数据无效."}, 400

    # 校验 base64 长度后再解码
    try:
        header, encoded = picdata.split(',', 1)
    except (ValueError, AttributeError):
        return {"code": 400, "message": "头像数据无效."}, 400

    if len(encoded) > MAX_AVATAR_B64_LEN:
        return {"code": 400, "message": "头像文件过大 (最大 2MB)."}, 400

    try:
        binary_data = base64.b64decode(encoded)
    except (ValueError, binascii.Error):
        return {"code": 400, "message": "头像数据无效."}, 400

    # 大小校验
    if len(binary_data) > MAX_AVATAR_SIZE:
        return {"code": 400, "message": "头像文件过大 (最大 2MB)."}, 400

    # 格式校验并确定真实扩展名
    ext = _detect_image_extension(binary_data)
    if not ext:
        return {"code": 400, "message": "不支持的头像格式 (支持 JPEG/PNG/GIF/WebP)."}, 400

    avatarfilepath = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'web', 'assets', 'img', 'avatar'
    )
    os.makedirs(avatarfilepath, exist_ok=True)

    random_suffix = ''.join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(6))
    filename = f"{user_id}_{random_suffix}{ext}"
    avatar_path = os.path.join(avatarfilepath, filename)

    old_avatar = ""
    file_written = False
    connection = db.get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT avatar FROM users WHERE id = %s", (user_id,))
            row = cursor.fetchone()
            if row is None:
                return {"code": 404, "message": "User not found"}, 404
            old_avatar = row.get("avatar") or ""

        with open(avatar_path, 'wb') as avatar_file:
            avatar_file.write(binary_data)
        file_written = True

        avatar_url = f"{PICABRIDGE_URL}/assets/img/avatar/{filename}"
        with connection.cursor() as cursor:
            cursor.execute("UPDATE users SET avatar = %s WHERE id = %s", (avatar_url, user_id))
        connection.commit()
    except Exception:
        connection.rollback()
        if file_written and os.path.isfile(avatar_path):
            try:
                os.remove(avatar_path)
            except OSError:
                pass
        raise
    finally:
        connection.close()

    # 提交成功后清理头像目录内的旧头像
    if old_avatar and "/assets/img/avatar/" in old_avatar:
        old_name = os.path.basename(urlparse(old_avatar).path)
        if old_name and old_name != filename:
            real_dir = os.path.realpath(avatarfilepath)
            old_path = os.path.realpath(os.path.join(real_dir, old_name))
            if old_path.startswith(real_dir + os.sep) and os.path.isfile(old_path):
                try:
                    os.remove(old_path)
                except OSError:
                    pass

    return {"code": 200, "message": "Avatar uploaded successfully."}