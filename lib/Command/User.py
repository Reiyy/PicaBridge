import json
import pymysql

from lib import db

# 允许调用该命令的用户组
allow_groups = ["official"]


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


def run(comic_id, user_id, command_args):
    # 检测用户权限
    user_groups = db.get_user_characters(user_id)
    if not user_groups or not (set(user_groups) & set(allow_groups)):
        return {"status": False, "data": "你当前无权执行此命令！"}

    # 判断 comic_id 是否为指定值
    if comic_id != "5822a6e3ad7ede654696e482":
        return {"status": False, "data": "该命令为全局命令，只能在留言板中运行！"}

    if not command_args or len(command_args) < 1:
        return {"status": False, "data": "缺少子命令"}

    # 提取子命令标识
    subcommand_parts = command_args.split(" ", 1)
    subcommand = subcommand_parts[0]
    subcommand_args = subcommand_parts[1] if len(subcommand_parts) > 1 else ""

    # 子命令别名映射
    subcommand_map = {
        "email": UserEmail,
        "账号": UserEmail,
        "name": UserName,
        "昵称": UserName,
        "role": UpdateUserRoles,
        "权限组": UpdateUserRoles,
        "删除": DeleteUser,
        "del": DeleteUser,
        "title": UserTitle,
        "称号": UserTitle,
    }

    # 检查命令是否存在
    subcommand_function = subcommand_map.get(subcommand)
    if not subcommand_function:
        return {"status": False, "data": f"未知子命令：{subcommand}"}

    return subcommand_function(comic_id, user_id, subcommand_args)


# 修改账号名
def UserEmail(comic_id, user_id, subcommand_args):
    args = subcommand_args.split()
    if len(args) == 2:
        target_useremail, new_email = args
    elif len(args) == 1:
        target_useremail, new_email = None, args[0]
    else:
        return {"status": False, "data": f"未知的参数：{args}"}

    connection = db.get_db_connection()
    try:
        with connection.cursor() as cursor:
            target_id = user_id
            if target_useremail is not None:
                cursor.execute("SELECT id FROM users WHERE email = %s", (target_useremail,))
                user = cursor.fetchone()
                if not user:
                    return {"status": False, "data": f"未找到用户：{target_useremail}"}
                target_id = user["id"]

            cursor.execute("UPDATE users SET email = %s WHERE id = %s", (new_email, target_id))
            connection.commit()
        return {"status": True, "data": f"账号已改为：{new_email}"}
    except pymysql.IntegrityError:
        connection.rollback()
        return {"status": False, "data": f"账号已存在：{new_email}"}
    except Exception:
        connection.rollback()
        return {"status": False, "data": "修改账号失败！"}
    finally:
        connection.close()


# 修改用户昵称
def UserName(comic_id, user_id, subcommand_args):
    args = subcommand_args.split()
    if len(args) == 2:
        target_useremail, new_name = args
    elif len(args) == 1:
        target_useremail, new_name = None, args[0]
    else:
        return {"status": False, "data": f"未知的参数：{args}"}

    connection = db.get_db_connection()
    try:
        with connection.cursor() as cursor:
            target_id = user_id
            if target_useremail is not None:
                cursor.execute("SELECT id FROM users WHERE email = %s", (target_useremail,))
                user = cursor.fetchone()
                if not user:
                    return {"status": False, "data": f"未找到用户：{target_useremail}"}
                target_id = user["id"]

            cursor.execute("UPDATE users SET name = %s WHERE id = %s", (new_name, target_id))
            connection.commit()
        return {"status": True, "data": f"昵称已改为：{new_name}"}
    except pymysql.IntegrityError:
        connection.rollback()
        return {"status": False, "data": f"昵称已存在：{new_name}"}
    except Exception:
        connection.rollback()
        return {"status": False, "data": "修改昵称失败！"}
    finally:
        connection.close()


# 更新权限组
def UpdateUserRoles(comic_id, user_id, subcommand_args):
    args = subcommand_args.split()
    if len(args) == 2:
        target_useremail, roles_str = args
    elif len(args) == 1:
        target_useremail, roles_str = None, args[0]
    else:
        return {"status": False, "data": f"未知的参数：{args}"}

    if roles_str == "0":
        roles = set()
    else:
        valid_roles = {"knight", "official"}
        roles = {r.strip() for r in roles_str.split(",") if r.strip()}
        if not roles or not roles.issubset(valid_roles):
            return {"status": False, "data": f"传入权限组不合法：{roles}"}

    connection = db.get_db_connection()
    try:
        with connection.cursor() as cursor:
            if target_useremail is not None:
                cursor.execute("SELECT id, characters FROM users WHERE email = %s", (target_useremail,))
            else:
                cursor.execute("SELECT id, characters FROM users WHERE id = %s", (user_id,))
            user = cursor.fetchone()
            if not user:
                return {"status": False, "data": f"未找到用户：{target_useremail or user_id}"}

            target_id = user["id"]
            current_roles = _parse_characters_list(user.get("characters"))
            if "official" in current_roles and "official" not in roles:
                if _count_official_admins(cursor) <= 1:
                    return {"status": False, "data": "不能移除系统中最后一个管理员的 official 权限！"}

            roles_json = json.dumps(sorted(roles))
            cursor.execute("UPDATE users SET characters = %s WHERE id = %s", (roles_json, target_id))
            connection.commit()
        db.invalidate_user_auth_cache(target_id, revoke_legacy=False)
        if roles_str == "0":
            return {"status": True, "data": "已移除所有权限！"}
        return {"status": True, "data": f"权限组已改为：{roles_str}"}
    except Exception:
        connection.rollback()
        return {"status": False, "data": "修改权限组失败！"}
    finally:
        connection.close()


# 删除用户
def DeleteUser(comic_id, user_id, subcommand_args):
    target_useremail = subcommand_args.strip()
    if not target_useremail:
        return {"status": False, "data": "缺少要删除的用户名"}

    connection = db.get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT id, characters FROM users WHERE email = %s", (target_useremail,))
            user = cursor.fetchone()
            if not user:
                return {"status": False, "data": f"未找到用户：{target_useremail}"}

            target_id = user["id"]
            if target_id == user_id:
                return {"status": False, "data": "不能删除当前登录账号！"}

            if "official" in _parse_characters_list(user.get("characters")):
                if _count_official_admins(cursor) <= 1:
                    return {"status": False, "data": "不能删除系统中最后一个管理员！"}

            cursor.execute("DELETE FROM users WHERE id = %s", (target_id,))
            connection.commit()
        db.invalidate_user_auth_cache(target_id, revoke_legacy=True)
        return {"status": True, "data": f"已删除用户：{target_useremail}"}
    except Exception:
        connection.rollback()
        return {"status": False, "data": "删除用户失败！"}
    finally:
        connection.close()


# 修改用户称号
def UserTitle(comic_id, user_id, subcommand_args):
    args = subcommand_args.split()
    if len(args) == 2:
        target_useremail, new_title = args
    elif len(args) == 1:
        target_useremail, new_title = None, args[0]
    else:
        return {"status": False, "data": f"未知的参数：{args}"}

    connection = db.get_db_connection()
    try:
        with connection.cursor() as cursor:
            target_id = user_id
            if target_useremail is not None:
                cursor.execute("SELECT id FROM users WHERE email = %s", (target_useremail,))
                user = cursor.fetchone()
                if not user:
                    return {"status": False, "data": f"未找到用户：{target_useremail}"}
                target_id = user["id"]

            cursor.execute("UPDATE users SET title = %s WHERE id = %s", (new_title, target_id))
            connection.commit()
        return {"status": True, "data": f"称号已改为：{new_title}"}
    except Exception:
        connection.rollback()
        return {"status": False, "data": "修改称号失败！"}
    finally:
        connection.close()
