import json
import secrets
import string
import bcrypt
import jwt

from flask import jsonify
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from loguru import logger

import lib.db as db
from lib.config_loader import get_cached_config

_sys_random = secrets.SystemRandom()

def load_config():
    return get_cached_config()

config = load_config()

# 生成24位随机用户id
def generate_random_id():
    letters = [secrets.choice(string.ascii_lowercase) for _ in range(12)]  # 生成12个小写字母
    digits = [secrets.choice(string.digits) for _ in range(12)]  # 生成12个数字
    combined = letters + digits
    _sys_random.shuffle(combined)  # 混合并随机打乱
    random_id = ''.join(combined)
    logger.debug(f"生成用户ID: {random_id}")
    return random_id

# 生成密码哈希
def hash_password(password):
    salt = bcrypt.gensalt()
    hashed = bcrypt.hashpw(password.encode('utf-8'), salt)
    return hashed.decode('utf-8')

# 验证密码哈希
def verify_password(password, hashpassword):
    if not isinstance(password, str) or not isinstance(hashpassword, str) or not hashpassword:
        return False
    try:
        return bcrypt.checkpw(password.encode('utf-8'), hashpassword.encode('utf-8'))
    except (ValueError, TypeError):
        return False

# 生成jwt token
def generate_token(user_id, email, password_hash=None):
    cfg = load_config() or {}
    JWT_KEY = cfg.get('JWT_KEY') or config.get('JWT_KEY')
    payload = {
        "user_id": user_id,
        "email": email,
        "exp": datetime.now(timezone.utc) + timedelta(days=7),
        "iat": datetime.now(timezone.utc)
    }
    if password_hash:
        payload["ph"] = db.compute_password_fingerprint(password_hash)
    token = jwt.encode(payload, JWT_KEY, algorithm="HS256")
    logger.debug(f"为用户{user_id}|生成Token: {token}")
    return token

# 注册
def Register(data):
    cfg = load_config() or {}
    if not (cfg.get("SysConfig") or {}).get("AllowRegister", True):
        logger.info("注册请求被拒绝：当前已关闭新用户注册")
        return jsonify({"code": 403, "error": "1008", "message": "registration is disabled"}), 403

    if not isinstance(data, dict):
        return jsonify({"code": 400, "message": "Missing required fields"}), 400

    email = data.get('email')
    name = data.get('name')
    password = data.get('password')
    birthday = data.get('birthday')
    gender = data.get('gender')
    question1 = data.get('question1')
    answer1 = data.get('answer1')
    question2 = data.get('question2')
    answer2 = data.get('answer2')
    question3 = data.get('question3')
    answer3 = data.get('answer3')

    logger.debug(f"收到注册请求: {email}")

    # 检查必填字段
    if not all([email, name, password, birthday, gender]):
        logger.info("注册请求缺失必填字段")
        return jsonify({"code": 400, "message": "Missing required fields"}), 400

    # 连接数据库
    connection = db.get_db_connection()
    try:
        with connection.cursor() as cursor:
            # 检查用户名是否已存在
            cursor.execute("SELECT id FROM users WHERE email = %s", (email,))
            if cursor.fetchone():
                logger.info(f"注册失败: 用户名 {email} 已存在")
                return jsonify({"code": 400, "error": "1008", "message": "email is already exist"}), 400

            # 检查昵称是否已存在
            cursor.execute("SELECT id FROM users WHERE name = %s", (name,))
            if cursor.fetchone():
                logger.info(f"注册失败: 昵称 {name} 已存在")
                return jsonify({"code": 400, "error": "1009", "message": "name is already exist"}), 400

            # 生成随机ID
            user_id = generate_random_id()
            # 生成密码哈希
            hashpassword = hash_password(password)
            # 哈希密保答案
            hash_answer1 = hash_password(answer1) if answer1 else None
            hash_answer2 = hash_password(answer2) if answer2 else None
            hash_answer3 = hash_password(answer3) if answer3 else None

            # 写入用户信息至数据库
            cursor.execute("""
                INSERT INTO users (id, email, name, password, birthday, gender, 
                                   question1, answer1, question2, answer2, question3, answer3, 
                                   createdate, title, description, exp, level, role, avatar, 
                                   verified, characters, favourite, `like`) 
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 
                        %s, %s, %s, %s)
            """, (user_id, email, name, hashpassword, birthday, gender, 
                  question1, hash_answer1, question2, hash_answer2, question3, hash_answer3,
                  datetime.now(), "萌新", "还没有写哦~", 0, 1, "", "", 
                  False, json.dumps([]), json.dumps({}), json.dumps([])))

            connection.commit()

        logger.info(f"注册成功: {email} (ID: {user_id})")
        return jsonify({"code": 200, "message": "success"}), 200
    except Exception as e:
        connection.rollback()
        logger.error(f"注册失败: {e}")
        return jsonify({"code": 500, "message": "Internal server error"}), 500
    finally:
        connection.close()

# 登录
def SignIn(data):
    if not isinstance(data, dict):
        return jsonify({"code": 400, "message": "Missing required fields"}), 400

    email = data.get('email')
    password = data.get('password')

    # 检查必填字段
    if not email or not password or not isinstance(email, str) or not isinstance(password, str):
        return jsonify({"code": 400, "message": "Missing required fields"}), 400

    # 连接数据库
    connection = db.get_db_connection()
    try:
        with connection.cursor() as cursor:
            # 检查用户名和密码是否匹配
            cursor.execute("SELECT id, password FROM users WHERE email = %s", (email,))
            user = cursor.fetchone()

        if user is None:
            return jsonify({"code": 400, "error": "1004", "message": "invalid email or password", "detail": ":("}), 400

        user_id, hashpassword = user['id'], user['password']
        # 验证用户输入的密码是否匹配数据库中的哈希密码
        if not verify_password(password, hashpassword):
            return jsonify({"code": 400, "error": "1004", "message": "invalid email or password", "detail": ":("}), 400

        # 生成jwt token
        token = generate_token(user_id, email, password_hash=hashpassword)

        return jsonify({
            "code": 200,
            "message": "success",
            "data": {
                "token": token
            }
        }), 200
    finally:
        connection.close()


def ChangePasswd(user_id, data):
    if not isinstance(data, dict):
        return jsonify({"code": 400, "message": "Missing required fields"}), 400

    new_password = data.get('new_password')
    old_password = data.get('old_password')
    if not new_password or not old_password or not isinstance(new_password, str) or not isinstance(old_password, str):
        return jsonify({"code": 400, "message": "Missing required fields"}), 400

    # 连接数据库
    connection = db.get_db_connection()
    try:
        with connection.cursor() as cursor:
            # 查询用户信息
            cursor.execute("SELECT password FROM users WHERE id = %s", (user_id,))
            userinfo = cursor.fetchone()

            if userinfo is None:
                return jsonify({"code": 400, "error": "1004", "message": "invalid email or password", "detail": ":("}), 400

            old_hashpassword = userinfo['password']

            # 验证旧密码
            if not verify_password(old_password, old_hashpassword):
                return jsonify({"code": 401, "error": "1004", "message": "Invalid email or password"}), 401

            # 生成新密码哈希
            new_hashpassword = hash_password(new_password)

            # 更新密码
            cursor.execute("UPDATE users SET password = %s WHERE id = %s", (new_hashpassword, user_id))
            connection.commit()
            db.invalidate_user_auth_cache(user_id, revoke_legacy=True)

        return jsonify({"code": 200, "message": "success"})
    except Exception as e:
        connection.rollback()
        logger.error(f"修改密码失败: {e}")
        return jsonify({"code": 500, "message": "Internal server error"}), 500
    finally:
        connection.close()

# 忘记密码
def forgot_password(data):
    email = data.get("email") if isinstance(data, dict) else None
    if not email:
        return jsonify({"code": 400, "message": "Missing required fields"}), 400

    connection = db.get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT question1, question2, question3 FROM users WHERE email = %s', (email,))
            user_data = cursor.fetchone()

        if user_data:
            response = {
                "code": 200,
                "message": "success",
                "data": {
                    "question1": user_data["question1"],
                    "question2": user_data["question2"],
                    "question3": user_data["question3"]
                }
            }
        else:
            response = {
                "code": 404,
                "message": "User not found",
                "data": None
            }
        return jsonify(response)
    finally:
        connection.close()

# 生成随机临时密码
def generate_temp_password():
    letters = [secrets.choice(string.ascii_lowercase) for _ in range(3)]
    first_letter = secrets.choice(string.ascii_uppercase)
    letters.insert(0, first_letter)
    digits = [secrets.choice(string.digits) for _ in range(4)]
    return ''.join(letters) + ''.join(digits)

# 重置密码
def reset_password(data):
    if not isinstance(data, dict):
        return jsonify({"code": 400, "message": "Missing required fields"}), 400

    email = data.get("email")
    question_no = data.get("questionNo")
    answer = data.get("answer")

    if not email or str(question_no) not in ("1", "2", "3") or not isinstance(answer, str) or not answer:
        return jsonify({"code": 400, "message": "Invalid parameters", "data": None}), 400

    # 查询用户的答案
    connection = db.get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT id, answer1, answer2, answer3 FROM users WHERE email = %s', (email,))
            user_data = cursor.fetchone()

            if user_data:
                # 根据 questionNo 获取对应的正确答案
                correct_answer = user_data.get(f"answer{int(question_no)}")

                if correct_answer and verify_password(answer, correct_answer):
                    # 答案匹配，生成临时密码
                    temp_password = generate_temp_password()
                    temp_hashpassword = hash_password(temp_password)
                    cursor.execute("UPDATE users SET password = %s WHERE email = %s", (temp_hashpassword, email))
                    connection.commit()
                    db.invalidate_user_auth_cache(user_data.get("id"), revoke_legacy=True)
                    response = {
                        "code": 200,
                        "message": "success",
                        "data": {
                            "password": temp_password
                        }
                    }
                else:
                    response = {
                        "code": 401,
                        "message": "Incorrect answer",
                        "data": None
                    }
            else:
                response = {
                    "code": 404,
                    "message": "User not found",
                    "data": None
                }

        return jsonify(response)
    except Exception as e:
        connection.rollback()
        logger.error(f"重置密码失败: {e}")
        return jsonify({"code": 500, "message": "Internal server error"}), 500
    finally:
        connection.close()