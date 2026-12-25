import json
import bcrypt
from loguru import logger
from lib.db import get_db_connection, invalidate_user_auth_cache


def _parse_characters_list(raw):
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, list) else []
        except (json.JSONDecodeError, TypeError):
            return []
    return []


def _count_official_admins(cursor):
    cursor.execute("SELECT characters FROM users")
    count = 0
    for row in cursor.fetchall():
        if "official" in _parse_characters_list(row.get("characters")):
            count += 1
    return count


# 获取用户列表
def get_users(page=1, page_size=20, search=None):
    page = max(int(page or 1), 1)
    page_size = min(max(int(page_size or 20), 1), 100)

    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            offset = (page - 1) * page_size

            where_clause = ""
            params = []
            if search:
                where_clause = "WHERE name LIKE %s ESCAPE '|' OR email LIKE %s ESCAPE '|'"
                escaped = search.replace("|", "||").replace("%", "|%").replace("_", "|_")
                keyword = f"%{escaped}%"
                params = [keyword, keyword]

            # 总数
            count_sql = f"SELECT COUNT(*) as total FROM users {where_clause}"
            cursor.execute(count_sql, params)
            total = cursor.fetchone()["total"]

            # 分页查询
            query_sql = f"""
                SELECT id, name, title, characters, level, exp, createdate
                FROM users {where_clause}
                ORDER BY createdate DESC
                LIMIT %s OFFSET %s
            """
            cursor.execute(query_sql, params + [page_size, offset])
            users = cursor.fetchall()

            for user in users:
                for field in ["characters"]:
                    val = user.get(field)
                    if val and isinstance(val, str):
                        try:
                            user[field] = json.loads(val)
                        except (json.JSONDecodeError, TypeError):
                            pass
                if user.get("createdate"):
                    user["createdate"] = str(user["createdate"])

            return {
                "code": 200,
                "message": "success",
                "data": {
                    "users": users,
                    "total": total,
                    "page": page,
                    "page_size": page_size,
                },
            }, 200
    except Exception as e:
        logger.error("获取用户列表失败: {e}".format(e=e))
        return {"code": 500, "message": "获取用户列表失败"}, 500
    finally:
        connection.close()


# 获取单个用户详情
def get_user(user_id):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id, email, name, birthday, gender, createdate,
                          title, description, avatar, exp, level, role,
                          characters, mode,
                          question1, question2, question3
                   FROM users WHERE id = %s""",
                (user_id,),
            )
            user = cursor.fetchone()

            if not user:
                return {"code": 404, "message": "用户不存在"}, 404

            for field in ["characters"]:
                val = user.get(field)
                if val and isinstance(val, str):
                    try:
                        user[field] = json.loads(val)
                    except (json.JSONDecodeError, TypeError):
                        pass
            if user.get("createdate"):
                user["createdate"] = str(user["createdate"])
            if user.get("birthday"):
                user["birthday"] = str(user["birthday"])

            return {"code": 200, "message": "success", "data": user}, 200
    except Exception as e:
        logger.error("获取用户详情失败: {e}".format(e=e))
        return {"code": 500, "message": "获取用户详情失败"}, 500
    finally:
        connection.close()


# 允许修改的字段
UPDATABLE_FIELDS = {
    "name", "email", "birthday", "gender", "title", "description",
    "avatar", "level", "exp", "role", "characters", "mode",
    "question1", "question2", "question3",
}


# 更新用户信息
def update_user(user_id, data, operator_id=None):
    if not isinstance(data, dict) or not data:
        return {"code": 400, "message": "请求数据为空"}, 400

    fields = {k: v for k, v in data.items() if k in UPDATABLE_FIELDS}
    password = data.get("password")
    answer1 = data.get("answer1")
    answer2 = data.get("answer2")
    answer3 = data.get("answer3")

    if not fields and not password and not any([answer1, answer2, answer3]):
        return {"code": 400, "message": "没有可更新的字段"}, 400

    # 字段类型与枚举校验
    if "gender" in fields and fields["gender"] not in ("m", "f", "bot"):
        return {"code": 400, "message": "性别只能为 m、f 或 bot"}, 400
    if "mode" in fields and fields["mode"] not in ("sfw", "nsfw"):
        return {"code": 400, "message": "模式只能为 sfw 或 nsfw"}, 400
    for int_field in ("level", "exp"):
        if int_field in fields:
            val = fields[int_field]
            if isinstance(val, bool) or not isinstance(val, int):
                return {"code": 400, "message": f"{int_field} 必须是整数"}, 400
    if "characters" in fields:
        chars = fields["characters"]
        if not isinstance(chars, list) or not all(isinstance(c, str) for c in chars):
            return {"code": 400, "message": "用户组必须是字符串数组"}, 400
    if password is not None and not isinstance(password, str):
        return {"code": 400, "message": "密码格式无效"}, 400
    for idx, ans in enumerate((answer1, answer2, answer3), 1):
        if ans is not None and not isinstance(ans, str):
            return {"code": 400, "message": f"密保答案 {idx} 格式无效"}, 400

    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            # 检查用户是否存在
            cursor.execute("SELECT id, characters FROM users WHERE id = %s", (user_id,))
            target_user = cursor.fetchone()
            if not target_user:
                return {"code": 404, "message": "用户不存在"}, 404

            # 禁止摘除系统中最后一个管理员的 official 权限
            if "characters" in fields:
                current_roles = _parse_characters_list(target_user.get("characters"))
                if "official" in current_roles and "official" not in fields["characters"]:
                    if _count_official_admins(cursor) <= 1:
                        return {"code": 400, "message": "不能移除系统中最后一个管理员的 official 权限"}, 400

            # 检查name/email唯一性
            if "name" in fields:
                cursor.execute("SELECT id FROM users WHERE name = %s AND id != %s", (fields["name"], user_id))
                if cursor.fetchone():
                    return {"code": 400, "message": "名称已被占用"}, 400
            if "email" in fields:
                cursor.execute("SELECT id FROM users WHERE email = %s AND id != %s", (fields["email"], user_id))
                if cursor.fetchone():
                    return {"code": 400, "message": "邮箱已被占用"}, 400

            set_parts = []
            params = []
            for key, value in fields.items():
                if key == "characters" and isinstance(value, list):
                    set_parts.append(f"`{key}` = %s")
                    params.append(json.dumps(value, ensure_ascii=False))
                else:
                    set_parts.append(f"`{key}` = %s")
                    params.append(value)

            # 密码：留空不变，填写使用哈希保存
            if password:
                salt = bcrypt.gensalt()
                hashed = bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")
                set_parts.append("`password` = %s")
                params.append(hashed)

            # 密保答案：留空不变，填写使用哈希保存
            for i, answer in enumerate([answer1, answer2, answer3], 1):
                if answer:
                    salt = bcrypt.gensalt()
                    hashed = bcrypt.hashpw(answer.encode("utf-8"), salt).decode("utf-8")
                    set_parts.append(f"`answer{i}` = %s")
                    params.append(hashed)

            if not set_parts:
                return {"code": 400, "message": "没有可更新的字段"}, 400

            sql = f"UPDATE users SET {', '.join(set_parts)} WHERE id = %s"
            params.append(user_id)
            cursor.execute(sql, params)
            connection.commit()

        if password or "characters" in fields:
            invalidate_user_auth_cache(user_id, revoke_legacy=bool(password))

        return {"code": 200, "message": "success", "data": {"message": "用户信息已更新"}}, 200
    except Exception as e:
        connection.rollback()
        logger.error("更新用户信息失败: {e}".format(e=e))
        return {"code": 500, "message": "更新用户信息失败"}, 500
    finally:
        connection.close()


# 删除用户
def delete_user(user_id, operator_id=None):
    if operator_id and user_id == operator_id:
        return {"code": 400, "message": "不能删除当前登录的管理员账号"}, 400

    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT id, characters FROM users WHERE id = %s", (user_id,))
            target_user = cursor.fetchone()
            if not target_user:
                return {"code": 404, "message": "用户不存在"}, 404

            if "official" in _parse_characters_list(target_user.get("characters")):
                if _count_official_admins(cursor) <= 1:
                    return {"code": 400, "message": "不能删除系统中最后一个管理员账号"}, 400

            cursor.execute("DELETE FROM users WHERE id = %s", (user_id,))
            connection.commit()

        invalidate_user_auth_cache(user_id, revoke_legacy=True)
        return {"code": 200, "message": "success", "data": {"message": "用户已删除"}}, 200
    except Exception as e:
        connection.rollback()
        logger.error("删除用户失败: {e}".format(e=e))
        return {"code": 500, "message": "删除用户失败"}, 500
    finally:
        connection.close()
