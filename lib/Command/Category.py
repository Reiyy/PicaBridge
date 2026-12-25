import json
import re
import requests
import pymysql

from lib import db
from lib import api
from lib.comic_utils import match_categories
from lib.config_loader import get_cached_config

_VALID_ARCID_RE = re.compile(r'^[A-Za-z0-9_-]{1,128}$')

def load_config():
    return get_cached_config()

config = load_config()
LRR_URL = (config.get('lrr_Api') or '').rstrip('/')

# 允许调用该命令的用户组
allow_groups = ["official", "knight"]

def run(comic_id, user_id, command_args):
    # 检测用户权限
    user_groups = db.get_user_characters(user_id)
    if not user_groups or not (set(user_groups) & set(allow_groups)):
        return {"status": False, "data": "你当前无权执行此命令！"}

    if not command_args or len(command_args) < 1:
        return {"status": False, "data": "缺少子命令"}

    # 提取子命令标识
    subcommand_parts = command_args.split(" ", 1)
    subcommand = subcommand_parts[0]
    subcommand_args = subcommand_parts[1] if len(subcommand_parts) > 1 else ""
    
    # 子命令别名映射
    subcommand_map = {
        "auto": AutoCategory,
        "自动": AutoCategory,
    }

    # 检查命令是否存在
    subcommand_function = subcommand_map.get(subcommand)
    if not subcommand_function:
        return {"status": False, "data": f"未知子命令：{subcommand}"}

    return subcommand_function(comic_id, user_id, subcommand_args)

# 自动获取分类命令
def AutoCategory(comic_id, user_id, subcommand_args):
    if not isinstance(comic_id, str) or not _VALID_ARCID_RE.fullmatch(comic_id):
        return {"status": False, "data": "无效的漫画 ID"}

    # 获取 API 数据
    try:
        response = api._session.get(f"{LRR_URL}/api/archives/{comic_id}/metadata", headers=api.get_auth_header(), timeout=10)
        response.raise_for_status()
        metadata = response.json()
    except (requests.RequestException, ValueError) as e:
        return {"status": False, "data": f"API请求失败: {str(e)}"}

    if not isinstance(metadata, dict):
        return {"status": False, "data": "API返回格式无效"}

    # 获取 pagecount 并解析分类
    pagecount = metadata.get("pagecount", 0)
    tags = metadata.get("tags", "")
    categories = match_categories(tags, pagecount)

    # 先确保记录存在，释放连接后再写入以防连接池死锁
    if not db.comic_exists(comic_id):
        if not db.initcomic(comic_id) and not db.comic_exists(comic_id):
            return {"status": False, "data": "初始化漫画数据失败"}

    # 写入数据库
    connection = db.get_db_connection()
    try:
        with connection.cursor() as cursor:
            categories_json = json.dumps(categories, ensure_ascii=False)
            cursor.execute(
                "UPDATE comic_info SET categories = %s WHERE id = %s",
                (categories_json, comic_id)
            )
            connection.commit()

    except pymysql.MySQLError as e:
        connection.rollback()
        return {"status": False, "data": f"数据库操作失败: {str(e)}"}

    finally:
        connection.close()

    # 返回结果
    return {"status": True, "data": f"已添加分类: {categories}"}