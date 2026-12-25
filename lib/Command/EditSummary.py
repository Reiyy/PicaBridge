import json
import re
import requests

from lib.Command import initComic
from lib import db
from lib import api
from lib.config_loader import get_cached_config

_VALID_ARCID_RE = re.compile(r'^[A-Za-z0-9_-]{1,128}$')

# 加载配置文件
def load_config():
    return get_cached_config()

config = load_config()
LRR_URL = (config.get('lrr_Api') or '').rstrip('/')

# 允许调用该命令的用户组
allow_groups = ["official", "knight"]

# lanraragi验证头
def get_auth_header():
    return api.get_auth_header()

def run(comic_id, user_id, command_args):
    # 检测用户权限
    user_groups = db.get_user_characters(user_id)
    if not user_groups or not (set(user_groups) & set(allow_groups)):
        return {"status": False, "data": "你当前无权执行此命令！"}

    if not isinstance(comic_id, str) or not _VALID_ARCID_RE.fullmatch(comic_id):
        return {"status": False, "data": "无效的漫画 ID"}

    # 获取当前漫画元数据
    get_url = f"{LRR_URL}/api/archives/{comic_id}/metadata"
    headers = get_auth_header()

    try:
        # 发送 GET 请求获取当前漫画信息
        get_response = api._session.get(get_url, headers=headers, timeout=10)
        get_response.raise_for_status()  # 如果请求失败，抛出异常

        # 获取当前返回的 JSON 数据
        get_response_data = get_response.json()
        if not isinstance(get_response_data, dict):
            return {"status": False, "data": "编辑漫画简介失败: API返回格式无效"}

        # 提取现有的 title 和 tags
        current_title = get_response_data.get("title", "")
        current_tags = get_response_data.get("tags", "")

        # 构造要发送的查询参数
        params = {
            "title": current_title,
            "tags": current_tags,
            "summary": command_args
        }

        # 发送 PUT 请求更新漫画简介
        put_response = api._session.put(get_url, params=params, headers=headers, timeout=10)
        put_response.raise_for_status()  # 如果请求失败，抛出异常

        # 获取响应的 JSON 数据
        put_response_data = put_response.json()

        # 检查返回的 success 状态
        if put_response.status_code == 200 and put_response_data.get("success", 0) == 1:
            result = initComic.AutoinitComicInfoFULL(comic_id, user_id, "")
            status = result.get("status", False)  # 获取状态标记
            if status:
                return {"status": True, "data": "漫画简介编辑成功！"}
            else:
                return {"status": False, "data": "编辑漫画简介成功，但自动更新元数据失败，请手动执行完全初始化命令！"}
        else:
            return {"status": False, "data": "编辑漫画简介失败"}

    except (requests.RequestException, ValueError) as e:
        # 处理请求错误并返回失败信息
        return {"status": False, "data": f"编辑漫画简介失败: {str(e)}"}