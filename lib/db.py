import hashlib
import pymysql
import json
import random
import time
import threading

from collections import Counter
from dbutils.pooled_db import PooledDB
from loguru import logger

from lib.config_loader import get_cached_config

# 读取配置文件
def load_config():
    return get_cached_config()


_auth_cache_lock = threading.Lock()
_auth_cache = {}
_revoked_legacy_iat = {}
_AUTH_CACHE_TTL = 5.0


def compute_password_fingerprint(password_hash):
    if not isinstance(password_hash, str) or not password_hash:
        return ""
    return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()[:16]


def invalidate_user_auth_cache(user_id, revoke_legacy=True):
    if not user_id:
        return
    with _auth_cache_lock:
        _auth_cache.pop(user_id, None)
        if revoke_legacy:
            _revoked_legacy_iat[user_id] = time.time()


def clear_all_auth_cache():
    with _auth_cache_lock:
        _auth_cache.clear()
        _revoked_legacy_iat.clear()


def verify_user_token_state(user_id, token_ph=None, token_iat=None):
    if not user_id:
        return False

    now_mono = time.monotonic()
    cached = None
    with _auth_cache_lock:
        entry = _auth_cache.get(user_id)
        if entry is not None and now_mono < entry[2]:
            cached = (entry[0], entry[1])

    if cached is None:
        connection = get_db_connection()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT password FROM users WHERE id = %s", (user_id,))
                row = cursor.fetchone()
        finally:
            connection.close()

        exists = bool(row)
        pwd_ph = compute_password_fingerprint(row.get("password")) if row else ""
        with _auth_cache_lock:
            _auth_cache[user_id] = (exists, pwd_ph, time.monotonic() + _AUTH_CACHE_TTL)
    else:
        exists, pwd_ph = cached

    if not exists:
        return False

    if token_ph is not None:
        return token_ph == pwd_ph

    with _auth_cache_lock:
        revoked_at = _revoked_legacy_iat.get(user_id)
    if revoked_at is not None:
        if token_iat is None:
            return False
        try:
            if float(token_iat) <= revoked_at:
                return False
        except (TypeError, ValueError):
            return False

    return True


class DBPool:
    _lock = threading.Lock()
    _pool = None

    @classmethod
    def get_pool(cls):
        if cls._pool is None:
            with cls._lock:
                if cls._pool is None:
                    config = load_config()
                    db_config = config['db']
                    
                    # 合并默认配置和用户配置
                    pool_config = {
                        'maxconnections': 10,
                        'mincached': 2,
                        'blocking': True,
                        'ping': 7
                    }
                    pool_config.update(db_config.get('pool', {}))

                    cls._pool = PooledDB(
                        creator=pymysql,
                        host=db_config['host'],
                        port=int(db_config.get('port', 3306)),
                        user=db_config['user'],
                        password=db_config.get('password', ''),
                        database=db_config['name'],
                        charset='utf8mb4',
                        cursorclass=pymysql.cursors.DictCursor,
                        **pool_config  # 应用连接池配置
                    )
        return cls._pool

def get_db_connection():
    return DBPool.get_pool().connection()


def _safe_json_loads(value, default):
    if value is None or value == "":
        return default() if callable(default) else default
    if isinstance(value, (list, dict)):
        return value
    try:
        parsed = json.loads(value)
        expected_type = type(default()) if callable(default) else type(default)
        if isinstance(parsed, expected_type):
            return parsed
    except (json.JSONDecodeError, TypeError):
        pass
    return default() if callable(default) else default


def _format_user_row(user):
    if user is None:
        return None
    return {
        "id": user.get("id"),
        "email": user.get("email"),
        "name": user.get("name"),
        "birthday": user.get("birthday"),
        "gender": user.get("gender"),
        "createdate": user.get("createdate"),
        "title": user.get("title"),
        "description": user.get("description"),
        "exp": user.get("exp"),
        "level": user.get("level"),
        "role": user.get("role"),
        "avatar": user.get("avatar"),
        "frame": user.get("frame"),
        "verified": user.get("verified"),
        "characters": user.get("characters") if user.get("characters") else None,
        "favourite": user.get("favourite") if user.get("favourite") else None,
        "likeComments": user.get("likeComments") if user.get("likeComments") else None,
    }


def _format_comic_row(comic):
    if comic is None:
        return None
    return {
        "id": comic.get("id"),
        "creator": comic.get("creator"),
        "title": comic.get("title"),
        "description": comic.get("description"),
        "author": comic.get("author"),
        "chineseTeam": comic.get("chineseTeam"),
        "categories": comic.get("categories") if comic.get("categories") else None,
        "tags": comic.get("tags") if comic.get("tags") else None,
        "pagesCount": comic.get("pagesCount"),
        "epsCount": comic.get("epsCount"),
        "finished": comic.get("finished"),
        "updated_at": comic.get("updated_at"),
        "created_at": comic.get("created_at"),
        "allowDownload": comic.get("allowDownload"),
        "allowComment": comic.get("allowComment"),
        "viewsCount": comic.get("viewsCount"),
        "likesCount": comic.get("likesCount"),
        "commentsCount": comic.get("commentsCount"),
        "viewed_at": comic.get("viewed_at") if comic.get("viewed_at") else None,
    }


_USER_SELECT_COLS = (
    "id, email, name, birthday, gender, createdate, title, description, "
    "exp, level, role, avatar, frame, verified, characters, favourite, likeComments"
)

_COMIC_SELECT_COLS = (
    "id, creator, title, description, author, chineseTeam, categories, tags, "
    "pagesCount, epsCount, finished, updated_at, created_at, allowDownload, "
    "allowComment, viewsCount, likesCount, commentsCount"
)

_COMIC_SELECT_COLS_WITH_VIEWED = _COMIC_SELECT_COLS + ", viewed_at"


# 获取数据库用户信息
def get_user_info(user_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT {_USER_SELECT_COLS} FROM users WHERE id = %s", (user_id,))
            user = cursor.fetchone()
            return _format_user_row(user)
    finally:
        connection.close()


# 批量获取数据库用户信息
def get_users_info_batch(user_ids):
    unique_ids = list(dict.fromkeys(uid for uid in (user_ids or []) if uid))
    if not unique_ids:
        return {}

    result = {}
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            for i in range(0, len(unique_ids), 500):
                chunk = unique_ids[i:i + 500]
                placeholders = ",".join(["%s"] * len(chunk))
                cursor.execute(
                    f"SELECT {_USER_SELECT_COLS} FROM users WHERE id IN ({placeholders})",
                    tuple(chunk)
                )
                for row in cursor.fetchall():
                    formatted = _format_user_row(row)
                    result[formatted["id"]] = formatted
        return result
    finally:
        connection.close()


# 按经验值获取排行榜前N名用户
def get_top_users_by_exp(limit=50):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT {_USER_SELECT_COLS} FROM users ORDER BY exp DESC LIMIT %s",
                (limit,)
            )
            return [_format_user_row(row) for row in cursor.fetchall()]
    finally:
        connection.close()


# 获取用户点赞过的评论ID集合
def get_user_like_comments_set(user_id):
    if not user_id:
        return set()
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT `likeComments` FROM users WHERE id = %s", (user_id,))
            row = cursor.fetchone()
            if not row:
                return set()
            return set(_safe_json_loads(row.get("likeComments"), list))
    finally:
        connection.close()


# 获取数据库漫画信息
def get_comic_info(comic_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT {_COMIC_SELECT_COLS} FROM comic_info WHERE id = %s", (comic_id,))
            comic = cursor.fetchone()
            return _format_comic_row(comic)
    finally:
        connection.close()


# 批量获取数据库漫画信息
def get_comics_info_batch(comic_ids, include_viewed_at=False):
    unique_ids = list(dict.fromkeys(cid for cid in (comic_ids or []) if cid))
    if not unique_ids:
        return {}

    cols = _COMIC_SELECT_COLS_WITH_VIEWED if include_viewed_at else _COMIC_SELECT_COLS
    result = {}
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            for i in range(0, len(unique_ids), 500):
                chunk = unique_ids[i:i + 500]
                placeholders = ",".join(["%s"] * len(chunk))
                cursor.execute(
                    f"SELECT {cols} FROM comic_info WHERE id IN ({placeholders})",
                    tuple(chunk)
                )
                for row in cursor.fetchall():
                    formatted = _format_comic_row(row)
                    result[formatted["id"]] = formatted
        return result
    finally:
        connection.close()

def comic_exists(comic_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM comic_info WHERE id = %s", (comic_id,))
            return cursor.fetchone() is not None
    finally:
        connection.close()

def plus_comic_viewsCount(comic_id):
    connection = get_db_connection()
    current_timestamp = int(time.time())  # 获取当前时间戳

    try:
        with connection.cursor() as cursor:
            # 更新浏览量计数及添加浏览时间戳
            cursor.execute(
                "UPDATE comic_info SET viewsCount = COALESCE(viewsCount, 0) + 1, "
                "viewed_at = JSON_ARRAY_APPEND(IFNULL(NULLIF(viewed_at, ''), '[]'), '$', %s) "
                "WHERE id = %s",
                (current_timestamp, comic_id)
            )
            updated = 1 if cursor.rowcount > 0 else 0
            connection.commit()

            # 懒清理，只保留最近1000条时间戳
            if updated and random.randint(1, 10) == 1:
                try:
                    cursor.execute(
                        "SELECT JSON_LENGTH(viewed_at) AS cnt FROM comic_info WHERE id = %s",
                        (comic_id,)
                    )
                    len_row = cursor.fetchone()
                    try:
                        cnt = int(len_row.get("cnt") or 0) if len_row else 0
                    except (TypeError, ValueError):
                        cnt = 0

                    if cnt > 1000:
                        cursor.execute(
                            "SELECT viewed_at FROM comic_info WHERE id = %s FOR UPDATE",
                            (comic_id,)
                        )
                        locked_row = cursor.fetchone()
                        ts_list = _safe_json_loads(locked_row.get("viewed_at") if locked_row else None, list)
                        if len(ts_list) > 1000:
                            cursor.execute(
                                "UPDATE comic_info SET viewed_at = %s WHERE id = %s",
                                (json.dumps(ts_list[-1000:]), comic_id)
                            )
                            connection.commit()
                        else:
                            connection.rollback()
                except pymysql.MySQLError as e:
                    connection.rollback()
                    logger.debug(f"清理 viewed_at 跳过 ({comic_id}): {e}")

            return updated
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

# 增加一次漫画点赞数
def plus_comic_likesCount(comic_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            sql = "UPDATE comic_info SET likesCount = COALESCE(likesCount, 0) + 1 WHERE id = %s"
            cursor.execute(sql, (comic_id,))
            connection.commit()
            return 1 if cursor.rowcount > 0 else 0
    finally:
        connection.close()

# 查询打哔咔的时间
def get_users_isPunched(user_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            sql = "SELECT isPunched FROM users WHERE id = %s"
            cursor.execute(sql, (user_id,))
            result = cursor.fetchone()
            return result['isPunched'] if result else None
    finally:
        connection.close()

# 更新打哔咔的时间为当前时间并增加10经验
def update_users_isPunched(user_id):
    connection = get_db_connection()
    try:
        current_timestamp = int(time.time())
        with connection.cursor() as cursor:
            sql = "UPDATE users SET isPunched = %s, exp = exp + 10 WHERE id = %s"
            cursor.execute(sql, (current_timestamp, user_id))
            connection.commit()
            return 1 if cursor.rowcount > 0 else 0
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


# 原子每日签到
def punch_in_user_atomic(user_id, today_start_ts, now_ts):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE users SET isPunched = %s, exp = COALESCE(exp, 0) + 10 "
                "WHERE id = %s AND (isPunched IS NULL OR isPunched < %s)",
                (now_ts, user_id, today_start_ts)
            )
            if cursor.rowcount > 0:
                connection.commit()
                return "punched"

            cursor.execute("SELECT 1 FROM users WHERE id = %s", (user_id,))
            if cursor.fetchone() is None:
                return "not_found"
            return "already"
    except Exception as e:
        connection.rollback()
        logger.error(f"Error in punch_in_user_atomic: {e}")
        return None
    finally:
        connection.close()


# 查询用户ID
def get_user_id(user_email):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            sql = "SELECT id FROM users WHERE email = %s"
            cursor.execute(sql, (user_email,))
            result = cursor.fetchone()
            if result:
                return result['id']
            return None
    except Exception as e:
        logger.error(f"Error retrieving user ID: {e}")
        return 0
    finally:
        connection.close()

# 点赞漫画
def like_comic(is_like, user_id, comic_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            # 行锁保护并发读写 JSON 字段
            cursor.execute("SELECT `like` FROM users WHERE id = %s FOR UPDATE", (user_id,))
            result = cursor.fetchone()

            if result is None:
                return False  # 用户不存在

            like_list = _safe_json_loads(result.get('like'), list)

            if is_like:  # 删除
                if comic_id in like_list:
                    like_list.remove(comic_id)
                    cursor.execute(
                        "UPDATE comic_info SET likesCount = GREATEST(COALESCE(likesCount, 0) - 1, 0) WHERE id = %s",
                        (comic_id,)
                    )
            else:  # 增加
                if comic_id not in like_list:
                    like_list.append(comic_id)
                    cursor.execute(
                        "UPDATE comic_info SET likesCount = COALESCE(likesCount, 0) + 1 WHERE id = %s",
                        (comic_id,)
                    )

            cursor.execute(
                "UPDATE users SET `like` = %s WHERE id = %s",
                (json.dumps(like_list, ensure_ascii=False), user_id)
            )
            connection.commit()
            return True

    except Exception as e:
        connection.rollback()
        logger.error(f"Error in like_comic: {e}")
        return 0
    finally:
        connection.close()


# 原子切换漫画点赞状态
def toggle_like_comic(user_id, comic_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT `like` FROM users WHERE id = %s FOR UPDATE", (user_id,))
            result = cursor.fetchone()
            if result is None:
                return None

            like_list = _safe_json_loads(result.get('like'), list)
            if comic_id in like_list:
                like_list.remove(comic_id)
                cursor.execute(
                    "UPDATE comic_info SET likesCount = GREATEST(COALESCE(likesCount, 0) - 1, 0) WHERE id = %s",
                    (comic_id,)
                )
                action = "unlike"
            else:
                like_list.append(comic_id)
                cursor.execute(
                    "UPDATE comic_info SET likesCount = COALESCE(likesCount, 0) + 1 WHERE id = %s",
                    (comic_id,)
                )
                action = "like"

            cursor.execute(
                "UPDATE users SET `like` = %s WHERE id = %s",
                (json.dumps(like_list, ensure_ascii=False), user_id)
            )
            connection.commit()
            return action
    except Exception as e:
        connection.rollback()
        logger.error(f"Error in toggle_like_comic: {e}")
        return None
    finally:
        connection.close()


# 收藏漫画
def favourite_comic(is_favourite, user_id, comic_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT favourite FROM users WHERE id = %s FOR UPDATE", (user_id,))
            result = cursor.fetchone()

            if result is None:
                return False  # 用户不存在

            favourite_dict = _safe_json_loads(result.get('favourite'), dict)
            current_timestamp = int(time.time())

            if is_favourite:  # 删除
                if comic_id in favourite_dict:
                    del favourite_dict[comic_id]
            else:  # 增加
                if comic_id not in favourite_dict:
                    favourite_dict[comic_id] = current_timestamp

            cursor.execute(
                "UPDATE users SET favourite = %s WHERE id = %s",
                (json.dumps(favourite_dict, ensure_ascii=False), user_id)
            )
            connection.commit()
            return True

    except Exception as e:
        connection.rollback()
        logger.error(f"Error in favourite_comic: {e}")
        return 0
    finally:
        connection.close()


# 原子切换漫画收藏状态
def toggle_favourite_comic(user_id, comic_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT favourite FROM users WHERE id = %s FOR UPDATE", (user_id,))
            result = cursor.fetchone()
            if result is None:
                return None

            favourite_dict = _safe_json_loads(result.get('favourite'), dict)
            if comic_id in favourite_dict:
                del favourite_dict[comic_id]
                action = "un_favourite"
            else:
                favourite_dict[comic_id] = int(time.time())
                action = "favourite"

            cursor.execute(
                "UPDATE users SET favourite = %s WHERE id = %s",
                (json.dumps(favourite_dict, ensure_ascii=False), user_id)
            )
            connection.commit()
            return action
    except Exception as e:
        connection.rollback()
        logger.error(f"Error in toggle_favourite_comic: {e}")
        return None
    finally:
        connection.close()


# 是否点赞漫画
def is_like_comic(user_id, comic_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT `like` FROM users WHERE id = %s", (user_id,))
            result = cursor.fetchone()
            if result is None:
                return False
            like_list = _safe_json_loads(result.get('like'), list)
            return comic_id in like_list
    except Exception as e:
        logger.error(f"Error in is_like_comic: {e}")
        return 0
    finally:
        connection.close()


# 是否收藏漫画
def is_favourite_comic(user_id, comic_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT favourite FROM users WHERE id = %s", (user_id,))
            result = cursor.fetchone()
            if result is None:
                return False
            favourite_dict = _safe_json_loads(result.get('favourite'), dict)
            return comic_id in favourite_dict
    except Exception as e:
        logger.error(f"Error in is_favourite_comic: {e}")
        return 0
    finally:
        connection.close()


# 获取收藏
def get_user_favourite(user_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT favourite FROM users WHERE id = %s", (user_id,))
            result = cursor.fetchone()
            if result is None:
                return None
            return _safe_json_loads(result.get('favourite'), dict)
    except Exception as e:
        logger.error(f"Error in get_user_favourite: {e}")
        return 0
    finally:
        connection.close()

# 获取点赞
def get_user_like(user_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            sql = "SELECT `like` FROM users WHERE id = %s"
            cursor.execute(sql, (user_id,))
            result = cursor.fetchone()

            if result is None:
                return None

            return _safe_json_loads(result.get('like'), list)
    except Exception as e:
        logger.error(f"Error in get_user_like: {e}")
        return 0
    finally:
        connection.close()

# 更新用户简介
def write_user_description(user_id, text):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            sql = "UPDATE users SET description = %s WHERE id = %s"
            cursor.execute(sql, (text, user_id))
            connection.commit()
            return True
    except Exception as e:
        connection.rollback()
        logger.error(f"Error in write_user_description: {e}")
        return False
    finally:
        connection.close()

# 获取所有用户id
def get_all_userid():
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            sql = "SELECT id FROM users"
            cursor.execute(sql)
            result = cursor.fetchall()
            return [row['id'] for row in result]
    except Exception as e:
        logger.error(f"Error in get_all_userid: {e}")
        return []
    finally:
        connection.close()

# 获取点赞评论
def is_like_comment(user_id, comment_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            sql = "SELECT `likeComments` FROM users WHERE id = %s"
            cursor.execute(sql, (user_id,))
            result = cursor.fetchone()

            if result is None:
                return False

            likeComments_list = _safe_json_loads(result.get('likeComments'), list)
            return comment_id in likeComments_list
    except Exception as e:
        logger.error(f"Error in is_like_comment: {e}")
        return 0
    finally:
        connection.close()

# 点赞评论
def like_comment(is_like, user_id, comment_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT `likeComments` FROM users WHERE id = %s FOR UPDATE", (user_id,))
            result = cursor.fetchone()

            if result is None:
                return False  # 用户不存在

            likeComments_list = _safe_json_loads(result.get('likeComments'), list)

            if is_like:  # 删除
                if comment_id in likeComments_list:
                    likeComments_list.remove(comment_id)
                    cursor.execute(
                        "UPDATE comments SET likesCount = GREATEST(COALESCE(likesCount, 0) - 1, 0) WHERE id = %s",
                        (comment_id,)
                    )
            else:  # 增加
                if comment_id not in likeComments_list:
                    likeComments_list.append(comment_id)
                    cursor.execute(
                        "UPDATE comments SET likesCount = COALESCE(likesCount, 0) + 1 WHERE id = %s",
                        (comment_id,)
                    )

            cursor.execute(
                "UPDATE users SET `likeComments` = %s WHERE id = %s",
                (json.dumps(likeComments_list, ensure_ascii=False), user_id)
            )
            connection.commit()
            return True

    except Exception as e:
        connection.rollback()
        logger.error(f"Error in like_comment: {e}")
        return 0
    finally:
        connection.close()


# 原子切换评论点赞状态
def toggle_like_comment(user_id, comment_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT `likeComments` FROM users WHERE id = %s FOR UPDATE", (user_id,))
            result = cursor.fetchone()
            if result is None:
                return None

            likeComments_list = _safe_json_loads(result.get('likeComments'), list)
            if comment_id in likeComments_list:
                likeComments_list.remove(comment_id)
                cursor.execute(
                    "UPDATE comments SET likesCount = GREATEST(COALESCE(likesCount, 0) - 1, 0) WHERE id = %s",
                    (comment_id,)
                )
                action = "unlike"
            else:
                likeComments_list.append(comment_id)
                cursor.execute(
                    "UPDATE comments SET likesCount = COALESCE(likesCount, 0) + 1 WHERE id = %s",
                    (comment_id,)
                )
                action = "like"

            cursor.execute(
                "UPDATE users SET `likeComments` = %s WHERE id = %s",
                (json.dumps(likeComments_list, ensure_ascii=False), user_id)
            )
            connection.commit()
            return action
    except Exception as e:
        connection.rollback()
        logger.error(f"Error in toggle_like_comment: {e}")
        return None
    finally:
        connection.close()

def initcomic(comic_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            # 检查是否已经存在对应的 comic_id
            cursor.execute("SELECT 1 FROM comic_info WHERE id = %s", (comic_id,))
            exists = cursor.fetchone()

            if exists:  # 如果记录已经存在
                return False

            # 插入默认值
            default_values = {
                "id": comic_id,
                "creator": "7v5za3f62102s6t81wue5uyo",
                "title": "",
                "description": "PicBridge - 哔咔桥",
                "author": "",
                "chineseTeam": "",
                "categories": "[]",
                "tags": "[]",
                "pagesCount": 1,
                "epsCount": 1,
                "finished": 1,
                "updated_at": int(time.time()),
                "created_at": int(time.time()),
                "allowDownload": 0,
                "allowComment": 1,
                "viewsCount": 0,
                "likesCount": 0,
                "commentsCount": 0,
                "viewed_at": "[]"
            }

            # 插入新记录
            cursor.execute("""
                INSERT INTO comic_info (id, creator, title, description, author, chineseTeam, 
                categories, tags, pagesCount, epsCount, finished, updated_at, created_at, 
                allowDownload, allowComment, viewsCount, likesCount, commentsCount, viewed_at)
                VALUES (%(id)s, %(creator)s, %(title)s, %(description)s, %(author)s, %(chineseTeam)s, 
                %(categories)s, %(tags)s, %(pagesCount)s, %(epsCount)s, %(finished)s, %(updated_at)s, 
                %(created_at)s, %(allowDownload)s, %(allowComment)s, %(viewsCount)s, %(likesCount)s, 
                %(commentsCount)s, %(viewed_at)s)
            """, default_values)

            connection.commit()

        return True

    except pymysql.MySQLError as e:
        connection.rollback()
        logger.error(f"数据库操作失败: {str(e)}")
        return False

    finally:
        connection.close()

# 自动同步漫画元数据到数据库
def sync_comic_metadata(comic_id, comic_data):
    from lib.comic_utils import extract_author, match_categories, clean_tags, extract_timestamp

    tags_str = comic_data.get("tags", "")
    pagecount = comic_data.get("pagecount") or 0
    title = comic_data.get("title", "")
    summary = comic_data.get("summary") or "PicaBridge - 哔咔桥"
    author = extract_author(tags_str)
    categories = match_categories(tags_str, pagecount)
    cleaned = clean_tags(tags_str)
    created_at = extract_timestamp(tags_str) or int(time.time())

    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO comic_info
                (id, creator, title, description, author, chineseTeam,
                 categories, tags, pagesCount, epsCount, finished, updated_at, created_at,
                 allowDownload, allowComment, viewsCount, likesCount, commentsCount, viewed_at)
                VALUES (%s, '7v5za3f62102s6t81wue5uyo', %s, %s, %s, '',
                        %s, %s, %s, 1, 1, %s, %s, 0, 1, 0, 0, 0, '[]')
                ON DUPLICATE KEY UPDATE
                    title = VALUES(title),
                    description = VALUES(description),
                    author = VALUES(author),
                    categories = VALUES(categories),
                    tags = VALUES(tags),
                    pagesCount = VALUES(pagesCount),
                    updated_at = VALUES(updated_at),
                    created_at = VALUES(created_at)
            """, (comic_id, title, summary, author,
                  json.dumps(categories, ensure_ascii=False),
                  json.dumps(cleaned, ensure_ascii=False),
                  pagecount, created_at, created_at))
            connection.commit()
            return True
    except pymysql.MySQLError as e:
        connection.rollback()
        logger.error(f"同步漫画元数据失败 {comic_id}: {str(e)}")
        return False
    finally:
        connection.close()


# 批量同步漫画元数据到数据库
def sync_comics_metadata_batch(comics_list):
    if not comics_list:
        return True

    from lib.comic_utils import extract_author, match_categories, clean_tags, extract_timestamp, load_config

    cfg = load_config() or {}
    categories_config = cfg.get("categories", {})
    now_ts = int(time.time())

    rows = []
    for comic_data in comics_list:
        if not isinstance(comic_data, dict):
            continue
        comic_id = comic_data.get("arcid") or comic_data.get("id")
        if not comic_id:
            continue
        tags_str = comic_data.get("tags", "")
        pagecount = comic_data.get("pagecount") or 0
        title = comic_data.get("title", "")
        summary = comic_data.get("summary") or "PicaBridge - 哔咔桥"
        author = extract_author(tags_str)
        categories = match_categories(tags_str, pagecount, categories_config=categories_config)
        cleaned = clean_tags(tags_str)
        created_at = extract_timestamp(tags_str) or now_ts
        rows.append((
            comic_id,
            title,
            summary,
            author,
            json.dumps(categories, ensure_ascii=False),
            json.dumps(cleaned, ensure_ascii=False),
            pagecount,
            created_at,
            created_at,
        ))

    if not rows:
        return True

    sql = """
        INSERT INTO comic_info
        (id, creator, title, description, author, chineseTeam,
         categories, tags, pagesCount, epsCount, finished, updated_at, created_at,
         allowDownload, allowComment, viewsCount, likesCount, commentsCount, viewed_at)
        VALUES (%s, '7v5za3f62102s6t81wue5uyo', %s, %s, %s, '',
                %s, %s, %s, 1, 1, %s, %s, 0, 1, 0, 0, 0, '[]')
        ON DUPLICATE KEY UPDATE
            title = VALUES(title),
            description = VALUES(description),
            author = VALUES(author),
            categories = VALUES(categories),
            tags = VALUES(tags),
            pagesCount = VALUES(pagesCount),
            updated_at = VALUES(updated_at),
            created_at = VALUES(created_at)
    """
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            for i in range(0, len(rows), 500):
                cursor.executemany(sql, rows[i:i + 500])
            connection.commit()
            return True
    except pymysql.MySQLError as e:
        connection.rollback()
        logger.error(f"批量同步漫画元数据失败: {str(e)}")
        return False
    finally:
        connection.close()


# 通过用户名获取用户id
def get_userid(user_name):
    # 获取数据库连接
    connection = get_db_connection()
    
    try:
        with connection.cursor() as cursor:
            sql = "SELECT id FROM users WHERE email = %s"
            cursor.execute(sql, (user_name,))
            result = cursor.fetchone()
            
            if result:
                return result['id']
            else:
                return None
    finally:
        connection.close()

# 获取用户的用户组
def get_user_characters(userid):
    connection = get_db_connection()
    
    try:
        with connection.cursor() as cursor:
            sql = "SELECT characters FROM users WHERE id = %s"
            cursor.execute(sql, (userid,))
            result = cursor.fetchone()
            
            if result:
                characters = result['characters']
                if isinstance(characters, str):
                    try:
                        characters = json.loads(characters)
                    except json.JSONDecodeError:
                        characters = []
                return characters if isinstance(characters, list) else []
            else:
                return []
    finally:
        connection.close()

# 获取关联推荐漫画
def get_recommend_comics(comic_id, limit=10, sfw_only=False):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT id, author, categories, tags, viewsCount
                FROM comic_info
                WHERE id = %s
            """, (comic_id,))

            current = cursor.fetchone()
            if not current:
                return []

            def to_set(field):
                if not field:
                    return set()
                if isinstance(field, list):
                    return set(field)
                if isinstance(field, str):
                    try:
                        data = json.loads(field)
                        return set(data) if isinstance(data, list) else set()
                    except Exception:
                        return set()
                return set()

            current_author = current.get("author")
            current_categories = to_set(current.get("categories"))
            current_tags = to_set(current.get("tags"))

            cursor.execute("""
                SELECT id, author, categories, tags, viewsCount
                FROM comic_info
                WHERE id != %s
                LIMIT 2000
            """, (comic_id,))

            candidates = cursor.fetchall()

        cfg = None
        if sfw_only:
            from lib import comic_utils
            cfg = comic_utils.load_config() or {}

        scored = []
        for comic in candidates:
            if sfw_only and not comic_utils.is_sfw_comic(comic.get("tags"), comic.get("categories"), config=cfg):
                continue

            score = 0
            author = comic.get("author")
            categories = to_set(comic.get("categories"))
            tags = to_set(comic.get("tags"))

            if author and author == current_author:
                score += 6

            score += len(current_tags & tags) * 3
            score += len(current_categories & categories) * 2

            if score > 0:
                scored.append({
                    "id": comic["id"],
                    "score": score,
                    "author": author
                })

        scored.sort(key=lambda x: x["score"], reverse=True)

        result = []
        author_count = {}
        for item in scored:
            author = item["author"]
            if author:
                count = author_count.get(author, 0)
                if count >= 3:
                    continue
                author_count[author] = count + 1
            result.append(item["id"])
            if len(result) >= limit:
                break

        return result
    finally:
        connection.close()


# 获取用户漫画推荐
def get_user_recommend_comics(user_id, limit=4, sfw_only=False):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT favourite, `like`
                FROM users
                WHERE id = %s
            """, (user_id,))
            user_record = cursor.fetchone()
            if not user_record:
                return []

            interacted_ids = set()
            favourite_data = _safe_json_loads(user_record.get("favourite"), dict)
            interacted_ids.update(favourite_data.keys())

            like_data = _safe_json_loads(user_record.get("like"), list)
            interacted_ids.update(like_data)

            if not interacted_ids:
                return []

            def to_list_safe(field):
                return _safe_json_loads(field, list)

            format_strings = ','.join(['%s'] * len(interacted_ids))
            cursor.execute(f"""
                SELECT categories, tags
                FROM comic_info
                WHERE id IN ({format_strings})
            """, tuple(interacted_ids))
            interacted_comics = cursor.fetchall()

            tag_counter = Counter()
            category_counter = Counter()
            for comic in interacted_comics:
                category_counter.update(to_list_safe(comic.get("categories")))
                tag_counter.update(to_list_safe(comic.get("tags")))

            if not tag_counter and not category_counter:
                return []

            cursor.execute(f"""
                SELECT id, author, categories, tags, viewsCount
                FROM comic_info
                WHERE id NOT IN ({format_strings})
                ORDER BY viewsCount DESC
                LIMIT 2000
            """, tuple(interacted_ids))
            candidates = cursor.fetchall()

        cfg = None
        if sfw_only:
            from lib import comic_utils
            cfg = comic_utils.load_config() or {}

        scored = []
        for comic in candidates:
            comic_categories = to_list_safe(comic.get("categories"))
            comic_tags = to_list_safe(comic.get("tags"))
            if sfw_only and not comic_utils.is_sfw_comic(comic_tags, comic_categories, config=cfg):
                continue

            score = 0
            author = comic.get("author")

            for tag in comic_tags:
                if tag in tag_counter:
                    score += tag_counter[tag] * 3
            for cat in comic_categories:
                if cat in category_counter:
                    score += category_counter[cat] * 2

            if score > 0:
                scored.append({
                    "id": comic["id"],
                    "score": score,
                    "author": author
                })

        scored.sort(key=lambda x: x["score"], reverse=True)

        result = []
        author_count = {}
        for item in scored:
            author = item["author"]
            if author:
                count = author_count.get(author, 0)
                if count >= 1:
                    continue
                author_count[author] = count + 1
            result.append(item["id"])
            if len(result) >= limit:
                break

        return result
    finally:
        connection.close()