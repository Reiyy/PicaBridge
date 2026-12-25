import pymysql
import json
import math
import string
import random
import time
import datetime

from flask import jsonify
from loguru import logger

import lib.db as db
from lib.comic_utils import format_avatar


def load_config():
    with open('config.json', 'r', encoding='utf-8') as f:
        return json.load(f)


config = load_config()
PICABRIDGE_URL = config.get('PicaBridge_URL')


def _format_comment_user(user_info):
    user_info = user_info or {}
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

    return {
        "_id": user_info.get("id"),
        "name": user_info.get("name"),
        "gender": user_info.get("gender"),
        "title": user_info.get("title"),
        "verified": bool(user_info.get("verified")),
        "exp": user_info.get("exp"),
        "level": user_info.get("level"),
        "characters": characters if isinstance(characters, list) else [],
        "role": user_info.get("role"),
        "avatar": format_avatar(user_info.get("avatar"), PICABRIDGE_URL),
        "slogan": user_info.get("description")
    }


# 点赞评论
def like_comment(user_id, comment_id):
    action = db.toggle_like_comment(user_id, comment_id)
    if action:
        return jsonify({
            "code": 200,
            "message": "success",
            "data": {
                "action": action
            }
        })
    return jsonify({
        "code": 500,
        "message": "操作失败"
    }), 500


# 创建随机主评论ID
def generate_comment_id():
    part1 = ''.join(random.choices(string.ascii_lowercase + string.digits, k=20))
    part2 = ''.join(random.choices(string.ascii_lowercase + string.digits, k=4))
    return part1 + part2


# 创建随机子评论ID
def generate_reply_comment_id(parent_id):
    part1 = parent_id[:20]  # 前20位为主评论ID
    part2 = ''.join(random.choices(string.ascii_lowercase + string.digits, k=4))  # 随机4位
    return part1 + part2


# 加载主评论列表
def load_comments(comic_id, page, user_id):
    connection = db.get_db_connection()

    try:
        with connection.cursor() as cursor:
            limit = 20
            page = max(int(page or 1), 1)
            offset = (page - 1) * limit

            # 查询置顶评论
            cursor.execute("""
                SELECT * FROM comments
                WHERE comic_id = %s AND isTop = 1
                ORDER BY created_at ASC
            """, (comic_id,))
            top_comments = cursor.fetchall()

            # 查询主评论 (parent_id为空且未被hideTop隐藏)
            cursor.execute("""
                SELECT * FROM comments
                WHERE comic_id = %s AND parent_id IS NULL AND COALESCE(hideTop, 0) = 0
                ORDER BY created_at DESC
                LIMIT %s OFFSET %s
            """, (comic_id, limit, offset))
            main_comments = cursor.fetchall()

            # 查询主评论总数
            cursor.execute("""
                SELECT COUNT(*) AS total FROM comments
                WHERE comic_id = %s AND parent_id IS NULL AND COALESCE(hideTop, 0) = 0
            """, (comic_id,))
            total_main_comments = cursor.fetchone()['total']
    except pymysql.MySQLError as e:
        logger.error(f"数据库错误: {e}")
        return {
            "code": 500,
            "message": "服务器内部错误"
        }, 500
    finally:
        connection.close()

    # 连接关闭后批量查询用户信息与点赞状态
    all_user_ids = [c['user_id'] for c in main_comments] + [c['user_id'] for c in top_comments]
    users_map = db.get_users_info_batch(all_user_ids)
    liked_comment_ids = db.get_user_like_comments_set(user_id) if (main_comments or top_comments) else set()

    comments_list = []
    for comment in main_comments:
        created_at_iso = datetime.datetime.fromtimestamp(
            comment['created_at'], tz=datetime.timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        comment_id = comment['id']
        comments_list.append({
            "_id": comment_id,
            "content": comment['content'],
            "_comic": comment['comic_id'],
            "totalComments": comment['commentsCount'],
            "isTop": bool(comment['isTop']),
            "hide": bool(comment['hide']),
            "created_at": created_at_iso,
            "id": comment_id,
            "likesCount": comment['likesCount'],
            "commentsCount": comment['commentsCount'],
            "_user": _format_comment_user(users_map.get(comment['user_id'])),
            "isLiked": comment_id in liked_comment_ids
        })

    pages = math.ceil(total_main_comments / limit) if total_main_comments > 0 else 0
    pagination_info = {
        "total": total_main_comments,
        "limit": limit,
        "page": page,
        "pages": pages
    }

    top_comments_list = []
    for top_comment in top_comments:
        top_id = top_comment['id']
        top_comments_list.append({
            "_id": top_id,
            "content": top_comment['content'],
            "_user": _format_comment_user(users_map.get(top_comment['user_id'])),
            "_comic": comic_id,
            "totalComments": top_comment['commentsCount'],
            "isTop": True,
            "hide": bool(top_comment['hide']),
            "created_at": datetime.datetime.fromtimestamp(
                top_comment['created_at'], tz=datetime.timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "likesCount": top_comment['likesCount'],
            "commentsCount": top_comment['commentsCount'],
            "isLiked": top_id in liked_comment_ids
        })

    return {
        "code": 200,
        "message": "success",
        "data": {
            "comments": {
                "docs": comments_list,
                "total": pagination_info['total'],
                "limit": pagination_info['limit'],
                "page": pagination_info['page'],
                "pages": pagination_info['pages']
            },
            "topComments": top_comments_list
        }
    }


# 发布主评论
def post_comment(comic_id, user_id, contentdata):
    connection = db.get_db_connection()
    content = contentdata["content"]

    try:
        with connection.cursor() as cursor:
            comment_id = generate_comment_id()
            current_time = int(time.time())

            cursor.execute("""
                INSERT INTO comments (id, comic_id, user_id, content, parent_id, created_at, likesCount, commentsCount, isTop, hide)
                VALUES (%s, %s, %s, %s, NULL, %s, 0, 0, 0, 0)
            """, (comment_id, comic_id, user_id, content, current_time))

            cursor.execute("""
                UPDATE comic_info SET commentsCount = COALESCE(commentsCount, 0) + 1 WHERE id = %s
            """, (comic_id,))
            connection.commit()

            return {
                "code": 200,
                "message": "success"
            }

    except pymysql.MySQLError as e:
        connection.rollback()
        logger.error(f"数据库错误: {e}")
        return {
            "code": 500,
            "message": "服务器内部错误"
        }, 500

    finally:
        connection.close()


# 发布子评论
def post_child_comment(parent_comment_id, user_id, childcontentdata):
    connection = db.get_db_connection()
    content = childcontentdata["content"]

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT comic_id FROM comments WHERE id = %s", (parent_comment_id,))
            comic_id_row = cursor.fetchone()
            comic_id = comic_id_row['comic_id'] if comic_id_row else None

            if comic_id is None:
                return {
                    "code": 404,
                    "message": "Parent comment not found."
                }, 404

            child_comment_id = generate_reply_comment_id(parent_comment_id)
            current_timestamp = int(time.time())

            cursor.execute("""
                INSERT INTO comments (id, comic_id, user_id, content, parent_id, created_at, likesCount, commentsCount, isTop, hide)
                VALUES (%s, %s, %s, %s, %s, %s, 0, 0, 0, 0)
            """, (child_comment_id, comic_id, user_id, content, parent_comment_id, current_timestamp))

            cursor.execute("""
                UPDATE comic_info SET commentsCount = COALESCE(commentsCount, 0) + 1 WHERE id = %s
            """, (comic_id,))

            cursor.execute("""
                UPDATE comments SET commentsCount = COALESCE(commentsCount, 0) + 1 WHERE id = %s
            """, (parent_comment_id,))

            connection.commit()

            return {
                "code": 200,
                "message": "success"
            }

    except pymysql.MySQLError as e:
        connection.rollback()
        logger.error(f"数据库错误: {e}")
        return {
            "code": 500,
            "message": "服务器内部错误"
        }, 500

    finally:
        connection.close()


# 加载子评论
def load_child_comments(parent_comment_id, page, user_id):
    connection = db.get_db_connection()

    try:
        with connection.cursor() as cursor:
            limit = 5
            page = max(int(page or 1), 1)
            offset = (page - 1) * limit

            cursor.execute("""
                SELECT * FROM comments
                WHERE parent_id = %s
                ORDER BY created_at DESC
                LIMIT %s OFFSET %s
            """, (parent_comment_id, limit, offset))
            child_comments = cursor.fetchall()

            cursor.execute("""
                SELECT COUNT(*) as total FROM comments WHERE parent_id = %s
            """, (parent_comment_id,))
            total_comments_count = cursor.fetchone()['total']
    except pymysql.MySQLError as e:
        logger.error(f"数据库错误: {e}")
        return {
            "code": 500,
            "message": "服务器内部错误"
        }, 500
    finally:
        connection.close()

    users_map = db.get_users_info_batch([c['user_id'] for c in child_comments])
    liked_comment_ids = db.get_user_like_comments_set(user_id) if child_comments else set()

    comments_list = []
    for comment in child_comments:
        comment_id = comment['id']
        comments_list.append({
            "_id": comment_id,
            "id": comment_id,
            "content": comment['content'],
            "_parent": parent_comment_id,
            "_comic": comment['comic_id'],
            "totalComments": comment['commentsCount'],
            "isTop": bool(comment['isTop']),
            "hide": bool(comment['hide']),
            "created_at": datetime.datetime.fromtimestamp(
                comment['created_at'], tz=datetime.timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "likesCount": comment['likesCount'],
            "isLiked": comment_id in liked_comment_ids,
            "_user": _format_comment_user(users_map.get(comment['user_id']))
        })

    total_pages = (total_comments_count + limit - 1) // limit if total_comments_count > 0 else 0

    return {
        "code": 200,
        "message": "success",
        "data": {
            "comments": {
                "docs": comments_list,
                "total": total_comments_count,
                "limit": limit,
                "page": str(page),
                "pages": total_pages
            }
        }
    }