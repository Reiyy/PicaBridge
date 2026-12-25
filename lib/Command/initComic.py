import json
import requests
import pymysql
import re

from lib import db
from lib import api
from lib.config_loader import get_cached_config

# 加载配置文件
def load_config():
    return get_cached_config()

config = load_config()
LRR_URL = (config.get('lrr_Api') or '').rstrip('/')

# 允许调用该命令的用户组
allow_groups = ["official", "knight"]
_VALID_ARCID_RE = re.compile(r'^[A-Za-z0-9_-]{1,128}$')


def _init_missing_comics(arcids, seen=None):
    if seen is None:
        seen = set()
    unique_arcids = []
    for aid in arcids:
        if isinstance(aid, str) and aid and aid not in seen:
            seen.add(aid)
            unique_arcids.append(aid)

    if not unique_arcids:
        return 0, 0

    existing_map = db.get_comics_info_batch(unique_arcids)
    success_count = 0
    error_count = 0
    for aid in unique_arcids:
        if aid in existing_map:
            continue
        if db.initcomic(aid):
            success_count += 1
        elif db.comic_exists(aid):
            continue
        else:
            error_count += 1
    return success_count, error_count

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
        "auto": AutoinitComic,
        "自动": AutoinitComic,
        "full": AutoinitComicInfoFULL,
        "完全": AutoinitComicInfoFULL,
    }

    # 检查命令是否存在
    subcommand_function = subcommand_map.get(subcommand)
    if not subcommand_function:
        return {"status": False, "data": f"未知子命令：{subcommand}"}
    
    return subcommand_function(comic_id, user_id, subcommand_args)

# 自动初始化漫画
def AutoinitComic(comic_id, user_id, subcommand_args):
    # 判断 comic_id 是否为指定值
    if comic_id != "5822a6e3ad7ede654696e482":
        return {"status": False, "data": "该命令为全局命令，只能在留言板中运行！"}

    # 判断subcommand_args的第一个元素
    if not subcommand_args:
        return {"status": False, "data": "缺少子命令参数"}
    
    subcommand = subcommand_args

    if subcommand == "all":
        return AutoinitComic_all()

    # 检查subcommand_args是否为“数字”或“数字,数字”形式
    if re.match(r"^\d+$", subcommand) or re.match(r"^\d+,\d+$", subcommand):
        return AutoinitComic_setpage(subcommand_args)

    return {"status": False, "data": f"未知的参数：{subcommand}"}


# 查询所有漫画数据并初始化未初始化的漫画
def AutoinitComic_all():
    try:
        response = api._session.get(f"{LRR_URL}/api/archives", headers=api.get_auth_header(), timeout=30)
        response.raise_for_status()  # 如果请求失败，抛出异常
        archives = response.json()
    except (requests.RequestException, ValueError) as e:
        return {"status": False, "data": f"请求API失败: {str(e)}"}

    if not isinstance(archives, list):
        return {"status": False, "data": "API返回格式无效"}

    arcids = [archive.get("arcid") for archive in archives if isinstance(archive, dict)]
    success_count, error_count = _init_missing_comics(arcids)

    # 构建结果信息
    if error_count == 0:
        return {"status": True, "data": f"共初始化：{success_count} 个项目。"}
    else:
        return {"status": False, "data": f"运行完成，但有部分项失败！\n成功：{success_count}，失败：{error_count}"}

# 查询指定页数的漫画数据并初始化未初始化的漫画
def AutoinitComic_setpage(subcommand_args):
    # 检查subcommand_args格式
    if ',' in subcommand_args:
        # 如果是 "数字,数字" 形式，解析为开始页和结束页
        try:
            start_page, end_page = map(int, subcommand_args.split(','))
        except ValueError:
            return {"status": False, "data": "无效的页码格式，应该是 '数字,数字'"}
    else:
        # 如果是 "数字" 形式，直接将页码作为整数
        try:
            start_page = int(subcommand_args)
            end_page = start_page
        except ValueError:
            return {"status": False, "data": "无效的页码格式，应该是一个数字"}
    
    # 初始化计数器
    success_count = 0
    error_count = 0
    seen = set()

    # 按页拉取并批量初始化，避免在持连接期间发起请求
    for page in range(start_page, end_page + 1):
        try:
            response = api._session.get(
                f"{LRR_URL}/api/search",
                params={"start": page, "sortby": "date_added", "order": "desc"},
                headers=api.get_auth_header(),
                timeout=10
            )
            response.raise_for_status()  # 如果请求失败，抛出异常
            payload = response.json()
            data = payload.get("data", []) if isinstance(payload, dict) else []
        except (requests.RequestException, ValueError) as e:
            return {"status": False, "data": f"请求API失败: {str(e)}"}

        if not isinstance(data, list):
            return {"status": False, "data": "API返回格式无效"}

        page_arcids = [item.get("arcid") for item in data if isinstance(item, dict)]
        s, err = _init_missing_comics(page_arcids, seen=seen)
        success_count += s
        error_count += err

    # 构建结果信息
    if error_count == 0:
        return {"status": True, "data": f"共初始化：{success_count} 个项目。"}
    else:
        return {"status": False, "data": f"运行完成，但有部分项失败！\n成功：{success_count}，失败：{error_count}"}
    
def AutoinitComicInfoFULL(comic_id, user_id, subcommand_args):
    comics_to_process = []
    # 判断 subcommand_args 的形式
    if subcommand_args == "all":
        # 判断 comic_id 是否为指定值
        if comic_id != "5822a6e3ad7ede654696e482":
            return {"status": False, "data": "该命令为全局命令，只能在留言板中运行！"}
        # 获取所有漫画数据
        try:
            response = api._session.get(f"{LRR_URL}/api/archives", headers=api.get_auth_header(), timeout=30)
            response.raise_for_status()
            comics_data = response.json()
        except (requests.RequestException, ValueError) as e:
            return {"status": False, "data": f"API请求失败: {str(e)}"}

        if not isinstance(comics_data, list):
            return {"status": False, "data": "API返回格式无效"}
        comics_to_process.extend(comics_data)

    elif re.match(r"^\d+$", subcommand_args) or re.match(r"^\d+,\d+$", subcommand_args):
        # 判断 comic_id 是否为指定值
        if comic_id != "5822a6e3ad7ede654696e482":
            return {"status": False, "data": "该命令为全局命令，只能在留言板中运行！"}
        # 如果是指定页数
        try:
            if ',' in subcommand_args:
                start_page, end_page = map(int, subcommand_args.split(','))
            else:
                start_page = int(subcommand_args)
                end_page = start_page
        except ValueError:
            return {"status": False, "data": "无效的页码格式，应该是 '数字' 或 '数字,数字'"}

        try:
            for page in range(start_page, end_page + 1):
                response = api._session.get(
                    f"{LRR_URL}/api/search",
                    params={"start": page, "sortby": "date_added", "order": "desc"},
                    headers=api.get_auth_header(),
                    timeout=10
                )
                response.raise_for_status()
                payload = response.json()
                comics_data = payload.get("data", []) if isinstance(payload, dict) else []
                if not isinstance(comics_data, list):
                    return {"status": False, "data": "API返回格式无效"}
                comics_to_process.extend(comics_data)
        except (requests.RequestException, ValueError) as e:
            return {"status": False, "data": f"API请求失败: {str(e)}"}

    elif len(subcommand_args) > 7:
        # 判断 comic_id 是否为指定值
        if comic_id != "5822a6e3ad7ede654696e482":
            return {"status": False, "data": "该命令为全局命令，只能在留言板中运行！"}
        if not _VALID_ARCID_RE.fullmatch(subcommand_args):
            return {"status": False, "data": "无效的漫画 ID"}
        # 如果是字母加数字混合形式，获取单本漫画的元数据
        try:
            response = api._session.get(f"{LRR_URL}/api/archives/{subcommand_args}/metadata", headers=api.get_auth_header(), timeout=10)
            response.raise_for_status()
            comics_data = response.json()
        except (requests.RequestException, ValueError) as e:
            return {"status": False, "data": f"API请求失败: {str(e)}"}
        if not isinstance(comics_data, dict):
            return {"status": False, "data": "API返回格式无效"}
        comics_to_process.append(comics_data)

    elif not subcommand_args:
        if not isinstance(comic_id, str) or not _VALID_ARCID_RE.fullmatch(comic_id):
            return {"status": False, "data": "无效的漫画 ID"}
        # 如果没有subcommand_args，使用 comic_id
        try:
            response = api._session.get(f"{LRR_URL}/api/archives/{comic_id}/metadata", headers=api.get_auth_header(), timeout=10)
            response.raise_for_status()
            comics_data = response.json()
        except (requests.RequestException, ValueError) as e:
            return {"status": False, "data": f"API请求失败: {str(e)}"}
        if not isinstance(comics_data, dict):
            return {"status": False, "data": "API返回格式无效"}
        comics_to_process.append(comics_data)

    else:
        return {"status": False, "data": "无效的 subcommand_args 格式"}

    if not db.sync_comics_metadata_batch(comics_to_process):
        return {"status": False, "data": "数据库更新失败"}

    return {"status": True, "data": "漫画信息初始化和元数据更新成功"}
