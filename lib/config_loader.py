import json
import os
import threading

_lock = threading.Lock()
_cache = {"key": None, "data": None}


def get_cached_config(path="config.json"):
    # 按文件路径、mtime_ns 与大小缓存配置
    abs_path = os.path.abspath(path)
    st = os.stat(abs_path)
    key = (abs_path, st.st_mtime_ns, st.st_size)

    with _lock:
        if _cache["key"] == key and _cache["data"] is not None:
            return _cache["data"]

    with open(abs_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    with _lock:
        _cache["key"] = key
        _cache["data"] = data

    return data


def invalidate_config_cache():
    # 清空配置缓存
    with _lock:
        _cache["key"] = None
        _cache["data"] = None
