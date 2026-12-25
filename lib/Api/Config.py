import json
import os
import sys
import threading
from collections import OrderedDict
from loguru import logger
import pymysql

from lib.config_loader import invalidate_config_cache

# 配置文件
CONFIG_PATH = 'config.json'

# PID 文件
PID_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'tmp', 'picabridge.pid')

# 脱敏字段
SENSITIVE_FIELDS = {"JWT_KEY", "lrr_Api_Key", "db.password"}

# 线程锁
_config_lock = threading.Lock()

# 读取配置
def load_config():
    with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
        return json.load(f, object_pairs_hook=OrderedDict)
    
def load_initconfig():
    with open('config.example.json', 'r', encoding='utf-8') as f:
        return json.load(f, object_pairs_hook=OrderedDict)

# 保存配置
def save_config(config_data):
    with _config_lock:
        try:
            with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
                json.dump(config_data, f, ensure_ascii=False, indent=4)
            invalidate_config_cache()
            logger.info("配置文件已保存！")
            return True
        except Exception as e:
            logger.error("保存配置文件失败: {e}".format(e=e))
            raise

# 重启服务
def restart_service():
    if sys.platform == 'win32':
        return {"code": 503, "message": "Windows环境下不支持该重启方式"}, 503
    try:
        import signal
        if not os.path.exists(PID_FILE):
            return {"code": 503, "message": "PID文件不存在，无法执行重启"}, 503
        with open(PID_FILE, 'r') as f:
            pid = int(f.read().strip())
        os.kill(pid, signal.SIGHUP)
        logger.info("已发送重启信号到进程 {pid}".format(pid=pid))
        return {"code": 200, "message": "success", "data": {"restarting": True}}, 200
    except ProcessLookupError:
        return {"code": 503, "message": "gunicorn 进程不存在"}, 503
    except Exception as e:
        logger.error("发送重启信号失败: {e}".format(e=e))
        return {"code": 500, "message": "重启失败"}, 500

# 脱敏处理
def _mask_sensitive_fields(config, fields, prefix=""):
    masked = {}
    for key, value in config.items():
        full_path = "{prefix}.{key}".format(prefix=prefix, key=key) if prefix else key
        if full_path in fields:
            masked[key] = "******"
        elif isinstance(value, dict):
            masked[key] = _mask_sensitive_fields(value, fields, full_path)
        else:
            masked[key] = value
    return masked

# 初始化状态检测
def is_init():
    if not os.path.exists(CONFIG_PATH):
        return False
    try:
        config = load_config()
        if config.get("is_init") is True:
            return True
        # 兼容旧版：配置中已包含所有必需字段时视为已初始化
        required = ["PicaBridge_URL", "JWT_KEY", "lrr_Api", "lrr_Api_Key", "db"]
        if all(config.get(f) for f in required) and isinstance(config.get("db"), dict) and config["db"].get("host"):
            config.pop("is_init", None)
            save_config({"is_init": True, **config})
            return True
        return False
    except Exception:
        return False

# 传入数据校验
def validate_config(data, require_full_db=False):
    if not isinstance(data, dict):
        return [{"field": "", "message": "配置数据必须是对象"}]

    errors = []

    if "JWT_KEY" in data:
        jwt_key = data["JWT_KEY"]
        if not isinstance(jwt_key, str) or not jwt_key:
            errors.append({"field": "JWT_KEY", "message": "必填项"})
        elif len(jwt_key) < 16:
            errors.append({"field": "JWT_KEY", "message": "长度不能少于16个字符"})

    if "Listen" in data:
        if not isinstance(data["Listen"], str) or ":" not in data["Listen"]:
            errors.append({"field": "Listen", "message": "格式应为 host:port"})

    if "PicaBridge_URL" in data:
        url = data["PicaBridge_URL"]
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            errors.append({"field": "PicaBridge_URL", "message": "必须是有效的 http/https URL"})

    if "lrr_Api" in data:
        url = data["lrr_Api"]
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            errors.append({"field": "lrr_Api", "message": "必须是有效的 http/https URL"})

    if "lrr_Api_Key" in data:
        if not isinstance(data["lrr_Api_Key"], str) or not data["lrr_Api_Key"].strip():
            errors.append({"field": "lrr_Api_Key", "message": "必填项"})

    if "db" in data:
        db_data = data["db"]
        if not isinstance(db_data, dict):
            errors.append({"field": "db", "message": "必须是对象"})
        else:
            if require_full_db:
                for f in ["host", "user", "name"]:
                    if not isinstance(db_data.get(f), str) or not db_data.get(f):
                        errors.append({"field": "db.{f}".format(f=f), "message": "必填项"})
                if "password" not in db_data:
                    errors.append({"field": "db.password", "message": "必填项"})
                elif not isinstance(db_data["password"], str):
                    errors.append({"field": "db.password", "message": "必须是字符串"})
            else:
                for f in ["host", "user", "password", "name"]:
                    if f in db_data and not isinstance(db_data[f], str):
                        errors.append({"field": "db.{f}".format(f=f), "message": "必须是字符串"})

            if "port" in db_data:
                port_val = db_data["port"]
                if isinstance(port_val, bool) or not isinstance(port_val, int) or not (1 <= port_val <= 65535):
                    errors.append({"field": "db.port", "message": "必须是 1-65535 的整数"})

            if "pool" in db_data:
                if not isinstance(db_data["pool"], dict):
                    errors.append({"field": "db.pool", "message": "必须是对象"})
                else:
                    pool = db_data["pool"]
                    for f in ["maxconnections", "mincached", "ping"]:
                        if f in pool and (isinstance(pool[f], bool) or not isinstance(pool[f], int)):
                            errors.append({"field": "db.pool.{f}".format(f=f), "message": "必须是整数"})
                    for f in ["blocking", "reset"]:
                        if f in pool and not isinstance(pool[f], bool):
                            errors.append({"field": "db.pool.{f}".format(f=f), "message": "必须是布尔值"})

    dict_keys = (
        "SysConfig", "URL_Mappings", "AD_Help_Pica", "categories",
        "SFW_categories", "LaunchImage", "announcements", "banners",
        "keywords", "FilterKeywords",
    )
    for key in dict_keys:
        if key in data and not isinstance(data[key], dict):
            errors.append({"field": key, "message": "必须是对象"})

    if "apps" in data and not isinstance(data["apps"], list):
        errors.append({"field": "apps", "message": "必须是数组"})

    if "SysConfig" in data and isinstance(data["SysConfig"], dict):
        if "Debug" in data["SysConfig"] and not isinstance(data["SysConfig"]["Debug"], bool):
            errors.append({"field": "SysConfig.Debug", "message": "必须是布尔值"})
        if "AllowRegister" in data["SysConfig"] and not isinstance(data["SysConfig"]["AllowRegister"], bool):
            errors.append({"field": "SysConfig.AllowRegister", "message": "必须是布尔值"})
        if "TrustProxy" in data["SysConfig"] and not isinstance(data["SysConfig"]["TrustProxy"], bool):
            errors.append({"field": "SysConfig.TrustProxy", "message": "必须是布尔值"})
        if "UpdateChannel" in data["SysConfig"] and data["SysConfig"]["UpdateChannel"] not in ("stable", "beta"):
            errors.append({"field": "SysConfig.UpdateChannel", "message": "必须是 stable 或 beta"})

    return errors

# 获取初始化状态
def init_status():
    try:
        return {"code": 200, "message": "success", "data": is_init()}, 200
    except Exception as e:
        logger.error("检测初始化状态失败: {e}".format(e=e))
        return {"code": 500, "message": "检测初始化状态失败"}, 500

# 写入初始化配置
def init_config(data):
    if is_init():
        return {"code": 403, "message": "初始化已完成，该API已禁用"}, 403

    if not isinstance(data, dict) or not data:
        return {"code": 400, "message": "请求数据不存在"}, 400

    data = dict(data)

    required_fields = ["PicaBridge_URL", "JWT_KEY", "lrr_Api", "lrr_Api_Key", "db"]
    missing = [f for f in required_fields if not data.get(f)]
    if missing:
        return {"code": 400, "message": "缺少必填字段: {fields}".format(fields=", ".join(missing))}, 400

    errors = validate_config(data, require_full_db=True)
    if errors:
        return {"code": 400, "message": "校验失败", "data": {"errors": errors}}, 400

    try:
        existing = load_initconfig()
    except Exception:
        existing = {}

    # 保持原有key顺序
    for key in list(existing.keys()):
        if key in data:
            existing[key] = data.pop(key)
    existing.update(data)
    existing["URL_Mappings"] = existing.get("URL_Mappings") or {}
    existing["URL_Mappings"]["lrr_img"] = existing["lrr_Api"]
    existing["URL_Mappings"]["assets"] = existing["PicaBridge_URL"]
    existing.pop("is_init", None)
    save_config({"is_init": True, **existing})

    return {"code": 200, "message": "success", "data": {"message": "初始化已完成", "restart_required": True}}, 200

# 测试数据库连接
def test_db_connection(data):
    if is_init():
        return {"code": 403, "message": "初始化已完成，该API已禁用"}, 403

    if not isinstance(data, dict) or not data:
        return {"code": 400, "message": "请求数据不存在"}, 400

    for f in ["host", "user", "name"]:
        if not isinstance(data.get(f), str) or not data.get(f):
            return {"code": 400, "message": "缺少或无效的字段: {f}".format(f=f)}, 400

    if "password" not in data or not isinstance(data.get("password"), str):
        return {"code": 400, "message": "缺少或无效的字段: password"}, 400

    port = data.get("port", 3306)
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        return {"code": 400, "message": "端口必须是 1-65535 的整数"}, 400

    try:
        conn = pymysql.connect(
            host=data["host"],
            port=port,
            user=data["user"],
            password=data["password"],
            database=data["name"],
            charset="utf8mb4",
            connect_timeout=5,
        )
        conn.close()
        return {"code": 200, "message": "success", "data": {"message": "数据库连接成功"}}, 200
    except pymysql.err.OperationalError as e:
        errno, errmsg = e.args
        if errno == 1045:
            msg = "数据库用户名或密码错误"
        elif errno == 1049:
            msg = "数据库 '{name}' 不存在".format(name=data["name"])
        elif errno == 2003:
            msg = "无法连接到数据库服务器，请检查主机地址和端口"
        elif errno == 2005:
            msg = "未知的数据库主机地址"
        else:
            msg = "数据库连接失败: {errmsg}".format(errmsg=errmsg)
        return {"code": 400, "message": msg}, 400
    except pymysql.err.InterfaceError as e:
        return {"code": 400, "message": "无法连接到数据库服务器: {e}".format(e=str(e))}, 400
    except Exception as e:
        logger.error("连接测试失败: {e}".format(e=e))
        return {"code": 500, "message": "数据库连接测试失败"}, 500

# 获取配置
def get_config(mask):
    try:
        config = load_config()
        if mask:
            config = _mask_sensitive_fields(config, SENSITIVE_FIELDS)
        return {"code": 200, "message": "success", "data": {"config": config, "sensitive_fields": list(SENSITIVE_FIELDS)}}, 200
    except Exception as e:
        logger.error("读取配置失败: {e}".format(e=e))
        return {"code": 500, "message": "读取配置失败"}, 500

# 写入配置
def set_config(data):
    if not isinstance(data, dict) or not data:
        return {"code": 400, "message": "请求数据为空"}, 400

    data = dict(data)
    data.pop("is_init", None)
    if not data:
        return {"code": 400, "message": "没有可更新的配置字段"}, 400

    errors = validate_config(data)
    if errors:
        return {"code": 400, "message": "验证失败", "data": {"errors": errors}}, 400

    try:
        config = load_config()
        old_config = json.dumps(config, sort_keys=True)
        if "db" in data and isinstance(data["db"], dict) and isinstance(config.get("db"), dict):
            config["db"].update(data.pop("db"))
        # 保持原有key顺序，更新已有key的值，新key追加到末尾
        for key in list(config.keys()):
            if key in data:
                config[key] = data.pop(key)
        config.update(data)
        save_config(config)
        new_config = json.dumps(config, sort_keys=True)
        restart_required = old_config != new_config
        return {"code": 200, "message": "success", "data": {"message": "配置已更新", "restart_required": restart_required}}, 200
    except Exception as e:
        logger.error("更新配置失败: {e}".format(e=e))
        return {"code": 500, "message": "更新配置失败"}, 500

# 备份配置
def backup():
    try:
        config = load_config()
        return {"code": 200, "message": "success", "data": config}, 200
    except Exception as e:
        logger.error("创建配置备份失败: {e}".format(e=e))
        return {"code": 500, "message": "创建配置备份失败"}, 500

# 恢复配置
def restore(data):
    if not isinstance(data, dict) or "config" not in data:
        return {"code": 400, "message": "未提供有效的备份数据"}, 400

    config_data = data["config"]
    if not isinstance(config_data, dict):
        return {"code": 400, "message": "配置数据格式错误"}, 400

    config_data = dict(config_data)

    required_fields = ["PicaBridge_URL", "JWT_KEY", "lrr_Api", "lrr_Api_Key", "db"]
    missing = [f for f in required_fields if not config_data.get(f)]
    if missing:
        return {"code": 400, "message": "缺少必填字段: {fields}".format(fields=", ".join(missing))}, 400

    if not isinstance(config_data.get("db"), dict):
        return {"code": 400, "message": "数据库配置格式错误"}, 400

    errors = validate_config(config_data, require_full_db=True)
    if errors:
        return {"code": 400, "message": "配置校验失败", "data": {"errors": errors}}, 400

    try:
        config_data.pop("is_init", None)
        save_config({"is_init": True, **config_data})
        logger.info("配置已从备份恢复")
        return {"code": 200, "message": "success", "data": {"message": "配置已从备份恢复", "restart_required": True}}, 200
    except Exception as e:
        logger.error("恢复配置失败: {e}".format(e=e))
        return {"code": 500, "message": "服务器内部错误"}, 500
