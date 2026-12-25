import json
from urllib.parse import urlparse

from lib.config_loader import get_cached_config


def load_config():
    return get_cached_config()


def _split_tags(tags_str):
    if not tags_str:
        return []
    return [tag.strip() for tag in tags_str.split(",") if tag.strip()]


def _parse_tag_or_cat_list(value):
    if not value:
        return []
    if isinstance(value, list):
        return [str(x).strip() for x in value if isinstance(x, str) and str(x).strip()]
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if isinstance(x, str) and str(x).strip()]
            except (json.JSONDecodeError, TypeError):
                pass
        return _split_tags(value)
    return []


# 按外层 Key 或 title 查找分类配置
def find_category_config(categories_map, name):
    if not isinstance(categories_map, dict) or not name:
        return None
    if name in categories_map and isinstance(categories_map[name], dict):
        return categories_map[name]
    for item in categories_map.values():
        if isinstance(item, dict) and item.get("title") == name:
            return item
    return None


# 格式化头像字段
def format_avatar(avatar_url, file_server=""):
    if not avatar_url or not isinstance(avatar_url, str):
        return {
            "originalName": "",
            "path": "",
            "fileServer": file_server or ""
        }
    if avatar_url.startswith(("http://", "https://")):
        path = urlparse(avatar_url).path.lstrip("/")
    else:
        path = avatar_url.lstrip("/")
    original_name = path.split("/")[-1] if path else ""
    return {
        "originalName": original_name,
        "path": path,
        "fileServer": file_server or ""
    }


# 提取作者信息
def extract_author(tags_str):
    for tag in _split_tags(tags_str):
        if tag.startswith("artist:"):
            return tag.split(":", 1)[1].strip()
        elif tag.startswith("艺术家:"):
            return tag.split(":", 1)[1].strip()
    return ""


# 分类匹配
def match_categories(tags_str, pagecount, categories_config=None):
    if categories_config is None:
        config = load_config()
        categories_config = config.get("categories", {})
    categories = ["短篇"] if (pagecount or 0) < 95 else ["长篇"]
    tags = _split_tags(tags_str)
    tag_set = set(tags)

    for category, data in categories_config.items():
        rule = data.get("rule", []) if isinstance(data, dict) else data

        if not rule or not isinstance(rule, (list, tuple)) or len(rule) < 2:
            continue

        match_mode = rule[0]
        match_tags = [t.strip() for t in rule[1:] if isinstance(t, str) and t.strip()]
        if not match_tags:
            continue

        if match_mode == 1 and all(tag in tag_set for tag in match_tags):
            categories.append(category)
        elif match_mode == 0 and any(any(tag in t for t in tags) for tag in match_tags):
            categories.append(category)

    return list(set(categories))


# 判断漫画是否符合 SFW 过滤条件
def is_sfw_comic(tags, categories=None, config=None):
    tag_list = _parse_tag_or_cat_list(tags)
    if any(t.endswith("无H") for t in tag_list):
        return True

    cat_list = _parse_tag_or_cat_list(categories)
    if "无H" in cat_list:
        return True

    cfg = config if config is not None else (load_config() or {})
    sfw_categories = cfg.get("SFW_categories") or {}
    if not isinstance(sfw_categories, dict) or not tag_list:
        return False

    tag_set = set(tag_list)
    for data in sfw_categories.values():
        rule = data.get("rule", []) if isinstance(data, dict) else data
        if not rule or not isinstance(rule, (list, tuple)) or len(rule) < 2:
            continue
        match_mode = rule[0]
        match_tags = [t.strip() for t in rule[1:] if isinstance(t, str) and t.strip()]
        if not match_tags:
            continue
        if match_mode == 1 and all(tag in tag_set for tag in match_tags):
            return True
        if match_mode == 0 and any(any(tag in t for t in tag_list) for tag in match_tags):
            return True

    return False


# 标签简化
def clean_tags(tags_str):
    cleaned_tags = []
    for tag in _split_tags(tags_str):
        if tag.startswith(("source:", "date_added:", "艺术家:", "artist:", "上传者:", "时间戳:",
                           "group:", "language:", "语言:汉语", "语言:翻译", "uploader:", "timestamp:")):
            continue
        elif tag.startswith("男性:"):
            cleaned_tags.append("男:" + tag[3:])
        elif tag.startswith("女性:"):
            cleaned_tags.append("女:" + tag[3:])
        else:
            cleaned_tags.append(tag)
    return cleaned_tags


# 时间戳提取
def extract_timestamp(tags_str):
    for tag in _split_tags(tags_str):
        if tag.startswith("date_added:"):
            try:
                return int(tag.split(":", 1)[1].strip())
            except ValueError:
                return None
    return None
