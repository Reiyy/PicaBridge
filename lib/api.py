import json
import base64
import re
import requests
from requests.adapters import HTTPAdapter
from loguru import logger

_VALID_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,128}$')


def _is_valid_id(value):
    return isinstance(value, str) and bool(_VALID_ID_RE.fullmatch(value))

# 加载配置文件
def load_config():
    with open('config.json', 'r', encoding='utf-8') as f:
        return json.load(f)


config = load_config()
LRR_URL = (config.get("lrr_Api") or "").rstrip("/")
LRR_API_KEY = config.get("lrr_Api_Key") or ""
REQUEST_TIMEOUT = (3, 10)
ALL_ARCHIVES_TIMEOUT = (3, 30)

_session = requests.Session()
_adapter = HTTPAdapter(pool_connections=10, pool_maxsize=20)
_session.mount("http://", _adapter)
_session.mount("https://", _adapter)


# lanraragi验证头
def get_auth_header():
    headers = {'Accept': 'application/json'}
    if LRR_API_KEY:
        encoded_key = base64.b64encode(LRR_API_KEY.encode('utf-8')).decode('ascii')
        headers['Authorization'] = f'Bearer {encoded_key}'
    return headers


def _get_json(path, params=None, timeout=REQUEST_TIMEOUT):
    if not LRR_URL:
        logger.warning("LANraragi API 地址未配置")
        return None
    url = f"{LRR_URL}{path}"
    try:
        response = _session.get(url, headers=get_auth_header(), params=params, timeout=timeout)
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as e:
        logger.warning(f"请求 LANraragi 失败 ({path}): {e}")
        return None


# 从 Lanraragi API 获取漫画元数据
def get_archive_metadata(comic_id):
    if not _is_valid_id(comic_id):
        logger.warning(f"非法的漫画 ID: {comic_id!r}")
        return None
    return _get_json(f"/api/archives/{comic_id}/metadata")


# 从 Lanraragi API 获取漫画档案
def get_extract_archive(comic_id):
    if not _is_valid_id(comic_id):
        logger.warning(f"非法的漫画 ID: {comic_id!r}")
        return None
    return _get_json(f"/api/archives/{comic_id}/files")


# 从 Lanraragi API 获取所有漫画元数据
def get_all_archives():
    return _get_json("/api/archives", timeout=ALL_ARCHIVES_TIMEOUT)


# 搜索 LANraragi 漫画档案
def search_archives(params=None):
    return _get_json("/api/search", params=params)


# 随机获取 LANraragi 漫画档案
def search_random_archives(params=None):
    return _get_json("/api/search/random", params=params)


# 创建新的合集
def new_tankoubon(name):
    if not LRR_URL:
        logger.warning("LANraragi API 地址未配置")
        return {"error": "LANraragi API 地址未配置"}
    url = f"{LRR_URL}/api/tankoubons"
    params = {'name': name}

    try:
        response = _session.put(url, headers=get_auth_header(), params=params, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as e:
        return {"error": str(e)}


# 将 档案 添加到指定合集
def add_archive_tankoubon(id, archive):
    if not LRR_URL:
        logger.warning("LANraragi API 地址未配置")
        return {"error": "LANraragi API 地址未配置"}
    if not _is_valid_id(id) or not _is_valid_id(archive):
        return {"error": "非法的合集或漫画 ID"}
    url = f"{LRR_URL}/api/tankoubons/{id}/{archive}"

    try:
        response = _session.put(url, headers=get_auth_header(), timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as e:
        return {"error": str(e)}