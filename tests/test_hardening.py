import base64
import importlib
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import date, datetime
from unittest.mock import MagicMock, patch

import pymysql

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)
os.chdir(SERVER_DIR)

import PicaBridge as pb_app
from lib import VER, account, announcements, api, comic_utils, comicinfo, comiclist, comment, config_loader, db, initplatform, leaderboard, search, upgrader, userinfo
from lib.Api import Config as api_config
from lib.Api import User as api_user
from lib.Command import Category as cmd_category
from lib.Command import EditSummary as cmd_edit_summary
from lib.Command import ModeChange as cmd_mode_change
from lib.Command import User as cmd_user
from lib.Command import initComic as cmd_init_comic


class FakeCursor:
    def __init__(self, fetchone_results=None, fetchall_results=None, rowcount=1):
        self.fetchone_results = list(fetchone_results or [])
        self.fetchall_results = list(fetchall_results or [])
        self.rowcount = rowcount
        self.executed = []
        self.executemany_calls = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def executemany(self, sql, seq_of_params):
        self.executemany_calls.append((sql, list(seq_of_params)))

    def fetchone(self):
        if self.fetchone_results:
            return self.fetchone_results.pop(0)
        return None

    def fetchall(self):
        if self.fetchall_results:
            return self.fetchall_results.pop(0)
        return []

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


class TestSecurityAndPermissions(unittest.TestCase):
    def setUp(self):
        db.clear_all_auth_cache()
        self._auth_patcher = patch("lib.db.verify_user_token_state", return_value=True)
        self._auth_patcher.start()
        self.addCleanup(self._auth_patcher.stop)

        self.client = pb_app.PicaBridge.test_client()
        self.normal_token = account.generate_token("user_normal", "normal@test")
        self.knight_token = account.generate_token("user_knight", "knight@test")
        self.admin_token = account.generate_token("user_admin", "admin@test")

    def test_pbapi_requires_official_group(self):
        endpoints = [
            ("GET", "/pbapi/config", None),
            ("PUT", "/pbapi/config", {"Listen": "0.0.0.0:7777"}),
            ("POST", "/pbapi/config/backup", None),
            ("POST", "/pbapi/config/restore", {"config": {}}),
            ("POST", "/pbapi/restart", None),
            ("GET", "/pbapi/users", None),
            ("GET", "/pbapi/users/u1", None),
            ("PUT", "/pbapi/users/u1", {"title": "test"}),
            ("DELETE", "/pbapi/users/u1", None),
            ("GET", "/pbapi/dashboard/status", None),
        ]

        for roles in ([], ["knight"], None):
            with patch("lib.db.get_user_characters", return_value=roles):
                token = self.knight_token if roles == ["knight"] else self.normal_token
                for method, path, body in endpoints:
                    resp = self.client.open(
                        path,
                        method=method,
                        headers={"authorization": token},
                        json=body,
                    )
                    self.assertEqual(resp.status_code, 403, f"Expected 403 for {method} {path} with roles={roles}")
                    self.assertEqual(resp.get_json().get("error"), "admin_required")

    def test_pbapi_allows_official_group(self):
        with patch("lib.db.get_user_characters", return_value=["knight", "official"]), \
             patch("lib.Api.Status.get_dashboard_status", return_value=({"code": 200, "data": {}}, 200)):
            resp = self.client.get("/pbapi/dashboard/status", headers={"authorization": self.admin_token})
            self.assertEqual(resp.status_code, 200)

    def test_jwt_revocation_on_delete_and_password_change(self):
        self._auth_patcher.stop()
        db.clear_all_auth_cache()

        pwd_hash_1 = account.hash_password("Pass1234!")
        pwd_hash_2 = account.hash_password("Pass5678!")
        token_v1 = account.generate_token("u_rev", "u_rev@test", password_hash=pwd_hash_1)
        legacy_token = account.generate_token("u_rev", "u_rev@test")

        # 1) 正常有效的 ph Token
        conn_ok = FakeConnection(FakeCursor(fetchone_results=[{"password": pwd_hash_1}]))
        with patch("lib.db.get_db_connection", return_value=conn_ok), \
             patch("lib.keywords.get_keywords", return_value={"code": 200, "data": {"keywords": []}}):
            resp = self.client.get("/keywords", headers={"authorization": token_v1})
            self.assertEqual(resp.status_code, 200)

        # 2) 用户已删除（查不到用户）应被拒 401
        db.clear_all_auth_cache()
        conn_deleted = FakeConnection(FakeCursor(fetchone_results=[None]))
        with patch("lib.db.get_db_connection", return_value=conn_deleted):
            resp = self.client.get("/keywords", headers={"authorization": token_v1})
            self.assertEqual(resp.status_code, 401)

        # 3) 修改密码后旧 ph Token 应立即被拒 401
        db.clear_all_auth_cache()
        conn_pwd_changed = FakeConnection(FakeCursor(fetchone_results=[{"password": pwd_hash_2}]))
        with patch("lib.db.get_db_connection", return_value=conn_pwd_changed):
            resp = self.client.get("/keywords", headers={"authorization": token_v1})
            self.assertEqual(resp.status_code, 401)

        # 4) 存量无 ph Token 在未改密/删号前放行，调用 invalidate_user_auth_cache(revoke_legacy=True) 后被拒
        db.clear_all_auth_cache()
        conn_legacy = FakeConnection(FakeCursor(fetchone_results=[{"password": pwd_hash_2}]))
        with patch("lib.db.get_db_connection", return_value=conn_legacy), \
             patch("lib.keywords.get_keywords", return_value={"code": 200, "data": {"keywords": []}}):
            resp = self.client.get("/keywords", headers={"authorization": legacy_token})
            self.assertEqual(resp.status_code, 200)

        db.invalidate_user_auth_cache("u_rev", revoke_legacy=True)
        conn_legacy2 = FakeConnection(FakeCursor(fetchone_results=[{"password": pwd_hash_2}]))
        with patch("lib.db.get_db_connection", return_value=conn_legacy2):
            resp = self.client.get("/keywords", headers={"authorization": legacy_token})
            self.assertEqual(resp.status_code, 401)

        self._auth_patcher.start()

    def test_verify_password_handles_corrupt_or_plaintext_hash(self):
        self.assertFalse(account.verify_password("1", "1"))
        self.assertFalse(account.verify_password("1", None))
        self.assertFalse(account.verify_password(None, "$2b$12$9k4Fs7cT.A9nk/B74pgTHeSW4ZYBiuzVmp/ufUuE13uMk3Sww2Gva"))

    def test_command_permission_blocks_empty_user_groups(self):
        with patch("lib.db.get_user_characters", return_value=[]):
            res_init = cmd_init_comic.run("5822a6e3ad7ede654696e482", "u1", "all")
            res_cat = cmd_category.run("c1", "u1", "auto")
            res_edit = cmd_edit_summary.run("c1", "u1", "new summary")

            self.assertFalse(res_init["status"])
            self.assertIn("无权", res_init["data"])
            self.assertFalse(res_cat["status"])
            self.assertIn("无权", res_cat["data"])
            self.assertFalse(res_edit["status"])
            self.assertIn("无权", res_edit["data"])

    def test_register_switch_blocks_when_disabled(self):
        with patch("lib.account.load_config", return_value={"SysConfig": {"Debug": False, "AllowRegister": False}}):
            resp = self.client.post("/auth/register", json={
                "email": "a", "name": "b", "password": "c", "birthday": "2000-01-01", "gender": "m"
            })
            self.assertEqual(resp.status_code, 403)
            self.assertEqual(resp.get_json()["message"], "registration is disabled")

    def test_register_allows_when_sysconfig_is_none(self):
        cursor = FakeCursor(fetchone_results=[None, None])
        conn = FakeConnection(cursor)
        with patch("lib.account.load_config", return_value={"SysConfig": None}), \
             patch("lib.db.get_db_connection", return_value=conn):
            resp = self.client.post("/auth/register", json={
                "email": "u_new", "name": "n_new", "password": "p1", "birthday": "2000-01-01", "gender": "m"
            })
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(conn.committed)
            self.assertTrue(conn.closed)

    def test_malformed_json_bodies_and_modeswitch_return_400(self):
        for endpoint in ("/auth/sign-in", "/auth/forgot-password", "/auth/reset-password"):
            resp = self.client.post(endpoint, data="not-json", content_type="application/json")
            self.assertEqual(resp.status_code, 400, f"Expected 400 for {endpoint}")

        resp_comment = self.client.post(
            "/comics/c1/comments",
            headers={"authorization": self.normal_token},
            json={"content": "   "},
        )
        self.assertEqual(resp_comment.status_code, 400)

        resp_avatar = self.client.put(
            "/users/avatar",
            headers={"authorization": self.normal_token},
            data="not-json",
            content_type="application/json",
        )
        self.assertEqual(resp_avatar.status_code, 400)

        resp_mode = self.client.post(
            "/modeswitch",
            headers={"authorization": self.normal_token},
        )
        self.assertEqual(resp_mode.status_code, 400)

        with patch("lib.comment.load_child_comments", return_value=({"code": 200, "data": {}}, 200)) as mock_child:
            resp_child = self.client.get(
                "/comments/cm1/childrens?page=abc",
                headers={"authorization": self.normal_token},
            )
            self.assertEqual(resp_child.status_code, 200)
            mock_child.assert_called_once_with("cm1", 1, "user_normal")

    def test_signin_wrong_password_returns_400(self):
        hashed = account.hash_password("right-pass")
        cursor = FakeCursor(fetchone_results=[{"id": "u1", "password": hashed}])
        conn = FakeConnection(cursor)
        with patch("lib.db.get_db_connection", return_value=conn):
            resp = self.client.post("/auth/sign-in", json={"email": "u1", "password": "wrong"})
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(resp.get_json()["error"], "1004")
            self.assertTrue(conn.closed)

    def test_static_redirect_path_sanitization(self):
        for bad_path in ("/static/../evil", "/static/thumbnail/../../etc", "/static/lrr_img/../secret"):
            resp = self.client.get(bad_path)
            self.assertEqual(resp.status_code, 400, f"Expected 400 for {bad_path}")

        resp_thumb = self.client.get("/static/thumbnail/abc_123")
        self.assertEqual(resp_thumb.status_code, 302)
        self.assertTrue(resp_thumb.headers["Location"].endswith("/api/archives/abc_123/thumbnail"))

        resp_lrr = self.client.get("/static/lrr_img/api/archives/1/page?page=1")
        self.assertEqual(resp_lrr.status_code, 302)
        self.assertIn("/api/archives/1/page?page=1", resp_lrr.headers["Location"])

    def test_comic_pages_route_preserves_error_status_code(self):
        with patch("lib.comicorder.get_pages", return_value={"code": 404, "message": "Comic metadata not found"}):
            resp = self.client.get("/comics/c1/order/1/pages", headers={"authorization": self.normal_token})
            self.assertEqual(resp.status_code, 404)

    def test_jwt_key_rotation_syncs_sign_and_verify(self):
        key_v1 = "old_jwt_secret_key_0123456789abcd"
        key_v2 = "new_jwt_secret_key_9876543210wxyz"
        with patch.object(pb_app, "load_config", return_value={"JWT_KEY": key_v1}), \
             patch.object(account, "load_config", return_value={"JWT_KEY": key_v1}):
            token_v1 = account.generate_token("u_rot", "rot@test")
            self.assertIsNotNone(pb_app.verify_token(token_v1))

        # 切换配置中的 JWT_KEY 后：旧 Token 立即失效，新签发 Token 立即通过验签
        with patch.object(pb_app, "load_config", return_value={"JWT_KEY": key_v2}), \
             patch.object(account, "load_config", return_value={"JWT_KEY": key_v2}), \
             patch("lib.keywords.get_keywords", return_value={"code": 200, "data": {"keywords": []}}):
            self.assertIsNone(pb_app.verify_token(token_v1))
            token_v2 = account.generate_token("u_rot", "rot@test")
            self.assertIsNotNone(pb_app.verify_token(token_v2))

            resp_old = self.client.get("/keywords", headers={"authorization": token_v1})
            self.assertEqual(resp_old.status_code, 401)
            resp_new = self.client.get("/keywords", headers={"authorization": token_v2})
            self.assertEqual(resp_new.status_code, 200)

    def test_trust_proxy_controls_proxy_fix(self):
        captured = []

        def fake_keywords(_user_id):
            captured.append(pb_app.request.remote_addr)
            return {"code": 200, "data": {"keywords": []}}

        # 默认 / TrustProxy=False：忽略 X-Forwarded-For，保留真实连接 IP
        with patch.object(pb_app, "load_config", return_value={"SysConfig": {"TrustProxy": False}}), \
             patch("lib.keywords.get_keywords", side_effect=fake_keywords):
            resp = self.client.get(
                "/keywords",
                headers={"authorization": self.normal_token, "X-Forwarded-For": "203.0.113.99"},
                environ_base={"REMOTE_ADDR": "192.168.1.50"},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(captured[-1], "192.168.1.50")

        # TrustProxy=True：信任反代透传的 X-Forwarded-For
        with patch.object(pb_app, "load_config", return_value={"SysConfig": {"TrustProxy": True}}), \
             patch("lib.keywords.get_keywords", side_effect=fake_keywords):
            resp = self.client.get(
                "/keywords",
                headers={"authorization": self.normal_token, "X-Forwarded-For": "203.0.113.99"},
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(captured[-1], "203.0.113.99")


class TestConfigAndApiClient(unittest.TestCase):
    def test_get_config_unmasked_works(self):
        sample_cfg = {"JWT_KEY": "secret1234567890", "lrr_Api_Key": "k", "db": {"password": "p"}}
        with patch("lib.Api.Config.load_config", return_value=sample_cfg):
            resp, code = api_config.get_config(False)
            self.assertEqual(code, 200)
            self.assertEqual(resp["data"]["config"]["JWT_KEY"], "secret1234567890")

    def test_validate_and_restore_rejects_invalid_and_requires_lrr_key(self):
        errs = api_config.validate_config({"SysConfig": {"AllowRegister": "nope"}, "JWT_KEY": "short", "lrr_Api_Key": ""})
        fields = {e["field"] for e in errs}
        self.assertIn("SysConfig.AllowRegister", fields)
        self.assertIn("JWT_KEY", fields)
        self.assertIn("lrr_Api_Key", fields)

        errs_none = api_config.validate_config({"SysConfig": None})
        self.assertTrue(any(e["field"] == "SysConfig" for e in errs_none))

        self.assertEqual(api_config.validate_config({"SysConfig": {"UpdateChannel": "stable"}}), [])
        self.assertEqual(api_config.validate_config({"SysConfig": {"UpdateChannel": "beta"}}), [])
        errs_ch = api_config.validate_config({"SysConfig": {"UpdateChannel": "nightly"}})
        self.assertEqual([e["field"] for e in errs_ch], ["SysConfig.UpdateChannel"])
        errs_ch_bool = api_config.validate_config({"SysConfig": {"UpdateChannel": True}})
        self.assertEqual([e["field"] for e in errs_ch_bool], ["SysConfig.UpdateChannel"])

        valid_base = {
            "PicaBridge_URL": "https://pica.example.com",
            "JWT_KEY": "secret1234567890",
            "lrr_Api": "http://127.0.0.1:3000",
            "lrr_Api_Key": "my-lrr-api-key",
            "db": {"host": "127.0.0.1", "user": "u", "password": "p", "name": "n"},
        }
        with patch("lib.Api.Config.save_config") as mock_save:
            for bad_cfg in (
                {},
                {**valid_base, "lrr_Api_Key": ""},
                {**valid_base, "lrr_Api_Key": "   "},
                {k: v for k, v in valid_base.items() if k != "lrr_Api_Key"},
                {**valid_base, "db": "not-a-dict"},
                {**valid_base, "db": {}},
                {**valid_base, "db": {"host": "127.0.0.1", "user": "u", "name": "n"}},
                {**valid_base, "PicaBridge_URL": "ftp://bad"},
            ):
                resp, code = api_config.restore({"config": bad_cfg})
                self.assertEqual(code, 400)
            mock_save.assert_not_called()

            # init_config 缺少或空 lrr_Api_Key 也应被拒绝
            with patch("lib.Api.Config.is_init", return_value=False):
                _, code_init_empty = api_config.init_config({**valid_base, "lrr_Api_Key": ""})
                _, code_init_missing = api_config.init_config({k: v for k, v in valid_base.items() if k != "lrr_Api_Key"})
                self.assertEqual(code_init_empty, 400)
                self.assertEqual(code_init_missing, 400)

            # 完整配置（含空 db.password）应允许恢复并强制写回 is_init=True
            valid_empty_db_pw = {**valid_base, "db": {"host": "127.0.0.1", "user": "u", "password": "", "name": "n"}}
            resp_ok, code_ok = api_config.restore({"config": valid_empty_db_pw})
            self.assertEqual(code_ok, 200)
            saved_cfg = mock_save.call_args[0][0]
            self.assertTrue(saved_cfg["is_init"])
            self.assertEqual(saved_cfg["lrr_Api_Key"], "my-lrr-api-key")
            self.assertEqual(saved_cfg["db"]["password"], "")

        # 兼容旧版 is_init：缺少 lrr_Api_Key 应视为未初始化
        with patch("lib.Api.Config.os.path.exists", return_value=True), \
             patch("lib.Api.Config.load_config", return_value={k: v for k, v in valid_base.items() if k != "lrr_Api_Key"}):
            self.assertFalse(api_config.is_init())

    def test_db_test_hides_internal_exception_details(self):
        with patch("lib.Api.Config.is_init", return_value=False), \
             patch("lib.Api.Config.pymysql.connect", side_effect=RuntimeError("SECRET_INTERNAL_TRACE")):
            resp, code = api_config.test_db_connection({
                "host": "127.0.0.1", "user": "u", "password": "p", "name": "n"
            })
            self.assertEqual(code, 500)
            self.assertNotIn("SECRET_INTERNAL_TRACE", resp["message"])

    def test_lrr_api_uses_session_auth_and_params(self):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"data": []}
        mock_resp.raise_for_status.return_value = None

        with patch.object(api, "LRR_URL", "http://lrr.local:3000"), \
             patch.object(api, "LRR_API_KEY", "mykey"), \
             patch.object(api._session, "get", return_value=mock_resp) as mock_get:
            res = api.search_archives({"filter": "a&b+c"})
            self.assertEqual(res, {"data": []})
            args, kwargs = mock_get.call_args
            self.assertEqual(args[0], "http://lrr.local:3000/api/search")
            self.assertEqual(kwargs["params"], {"filter": "a&b+c"})
            self.assertIn("Authorization", kwargs["headers"])
            self.assertEqual(kwargs["timeout"], api.REQUEST_TIMEOUT)

        with patch.object(api, "LRR_API_KEY", ""):
            self.assertNotIn("Authorization", api.get_auth_header())

        # 非法 ID 与未配置 LRR_URL 防护
        with patch.object(api._session, "get") as mock_get, \
             patch.object(api._session, "put") as mock_put:
            self.assertIsNone(api.get_archive_metadata("../evil"))
            self.assertIsNone(api.get_extract_archive("a/b"))
            self.assertIn("error", api.add_archive_tankoubon("SET_1", "../evil"))
            with patch.object(api, "LRR_URL", ""):
                self.assertIn("error", api.new_tankoubon("col1"))
                self.assertIn("error", api.add_archive_tankoubon("SET_1", "a1"))
            mock_get.assert_not_called()
            mock_put.assert_not_called()

    def test_set_config_blocks_is_init_overwrite(self):
        with patch("lib.Api.Config.load_config", return_value={"is_init": True, "SysConfig": {"Debug": False}}), \
             patch("lib.Api.Config.save_config") as mock_save:
            resp_only, code_only = api_config.set_config({"is_init": False})
            self.assertEqual(code_only, 400)
            mock_save.assert_not_called()

            resp_mix, code_mix = api_config.set_config({"is_init": False, "SysConfig": {"Debug": True}})
            self.assertEqual(code_mix, 200)
            saved_cfg = mock_save.call_args[0][0]
            self.assertTrue(saved_cfg["is_init"])
            self.assertTrue(saved_cfg["SysConfig"]["Debug"])

    def test_config_loader_mtime_cache_and_invalidation(self):
        config_loader.invalidate_config_cache()
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"v": 1}, f)

            first = config_loader.get_cached_config(cfg_path)
            second = config_loader.get_cached_config(cfg_path)
            self.assertIs(first, second)
            self.assertEqual(first["v"], 1)

            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"v": 222}, f)
            third = config_loader.get_cached_config(cfg_path)
            self.assertEqual(third["v"], 222)


class TestAdminUserAndCommandsProtection(unittest.TestCase):
    def test_api_user_prevents_self_delete_and_last_admin_removal(self):
        resp_self, code_self = api_user.delete_user("u1", operator_id="u1")
        self.assertEqual(code_self, 400)

        # 仅剩 1 个 official 管理员时禁止删除
        conn_last_del = FakeConnection(FakeCursor(
            fetchone_results=[{"id": "u2", "characters": '["official"]'}],
            fetchall_results=[[{"characters": '["official"]'}, {"characters": '["knight"]'}]],
        ))
        with patch("lib.Api.User.get_db_connection", return_value=conn_last_del):
            resp_last, code_last = api_user.delete_user("u2", operator_id="u1")
            self.assertEqual(code_last, 400)
            self.assertFalse(conn_last_del.committed)
            self.assertTrue(conn_last_del.closed)

        # 仅剩 1 个 official 管理员时禁止摘除 official 权限
        conn_last_role = FakeConnection(FakeCursor(
            fetchone_results=[{"id": "u2", "characters": '["official"]'}],
            fetchall_results=[[{"characters": '["official"]'}]],
        ))
        with patch("lib.Api.User.get_db_connection", return_value=conn_last_role):
            resp_role, code_role = api_user.update_user("u2", {"characters": ["knight"]}, operator_id="u1")
            self.assertEqual(code_role, 400)
            self.assertTrue(conn_last_role.closed)

        # 非法字段返回 400 且不打开连接
        with patch("lib.Api.User.get_db_connection") as mock_conn:
            _, code_g = api_user.update_user("u2", {"gender": "invalid"})
            _, code_m = api_user.update_user("u2", {"mode": "invalid"})
            self.assertEqual(code_g, 400)
            self.assertEqual(code_m, 400)
            mock_conn.assert_not_called()

    def test_api_user_like_escaping_and_pagination_bounds(self):
        cursor = FakeCursor(fetchone_results=[{"total": 0}], fetchall_results=[[]])
        conn = FakeConnection(cursor)
        with patch("lib.Api.User.get_db_connection", return_value=conn):
            resp, code = api_user.get_users(page=0, page_size=500, search="a%b_c|d")
            self.assertEqual(code, 200)
            self.assertEqual(resp["data"]["page"], 1)
            self.assertEqual(resp["data"]["page_size"], 100)
            self.assertIn("ESCAPE '|'", cursor.executed[0][0])
            self.assertEqual(cursor.executed[0][1], ["%a|%b|_c||d%", "%a|%b|_c||d%"])

    def test_command_user_guards_and_no_connection_leak(self):
        with patch("lib.db.get_db_connection") as mock_conn:
            res_bad = cmd_user.UserEmail("c1", "u1", "too many args here")
            self.assertFalse(res_bad["status"])
            mock_conn.assert_not_called()

        conn_self = FakeConnection(FakeCursor(fetchone_results=[{"id": "u1", "characters": '["official"]'}]))
        with patch("lib.db.get_db_connection", return_value=conn_self):
            res_self = cmd_user.DeleteUser("5822a6e3ad7ede654696e482", "u1", "admin")
            self.assertFalse(res_self["status"])
            self.assertTrue(conn_self.closed)


class TestComicUtilsAndLists(unittest.TestCase):
    def test_comic_utils_tags_avatar_and_sfw(self):
        tags = "language:chinese, artist:Sensei, 女性:黑丝, 男性:正太, other:ok, date_added:1700000000"
        self.assertEqual(comic_utils.extract_author(tags), "Sensei")
        self.assertEqual(comic_utils.extract_timestamp(tags), 1700000000)
        self.assertEqual(comic_utils.clean_tags(tags), ["女:黑丝", "男:正太", "other:ok"])

        fake_cfg = {
            "categories": {
                "萝莉": {"rule": [1, "女性:萝莉"]},
                "模糊萝莉": {"rule": [0, "萝莉"]},
                "汉语": {"rule": [0, "汉语"]},
                "无修正": {"rule": [0, "其他:无修正"]},
                "空规则": {"rule": None},
            },
            "SFW_categories": {
                "无H": {"rule": [1, "重新分类:无H"]},
            },
        }
        with patch("lib.comic_utils.load_config", return_value=fake_cfg):
            self.assertEqual(set(comic_utils.match_categories("女性:萝莉控", 20)), {"短篇", "模糊萝莉"})
            self.assertEqual(set(comic_utils.match_categories("语言:汉语, 女性:巨乳萝莉", 20)), {"短篇", "模糊萝莉", "汉语"})
            self.assertEqual(set(comic_utils.match_categories("女性:萝莉, 其他:无修正", 100)), {"长篇", "萝莉", "模糊萝莉", "无修正"})
            self.assertTrue(comic_utils.is_sfw_comic("重新分类:无H, 语言:汉语", config=fake_cfg))
            self.assertTrue(comic_utils.is_sfw_comic('["重新分类:无H"]', '["短篇"]', config=fake_cfg))
            self.assertFalse(comic_utils.is_sfw_comic('["女:黑丝"]', '["短篇"]', config=fake_cfg))

        cats_map = {"生肉": {"lrr_id": "SET_RAW", "title": "同人"}}
        self.assertEqual(comic_utils.find_category_config(cats_map, "生肉")["lrr_id"], "SET_RAW")
        self.assertEqual(comic_utils.find_category_config(cats_map, "同人")["lrr_id"], "SET_RAW")
        self.assertIsNone(comic_utils.find_category_config(cats_map, "不存在"))

        self.assertEqual(comic_utils.format_avatar(None, "https://pica")["path"], "")
        self.assertEqual(
            comic_utils.format_avatar("https://pica/assets/img/avatar/a.jpg", "https://pica"),
            {"originalName": "a.jpg", "path": "assets/img/avatar/a.jpg", "fileServer": "https://pica"},
        )

    def test_comiclist_unknown_category_and_sfw_params(self):
        with pb_app.PicaBridge.app_context():
            with patch("lib.ModeSwitch.GetMode", return_value="sfw"), \
                 patch("lib.comiclist.load_config", return_value={"categories": {}, "SFW_categories": {"无H": {"lrr_id": "SET_1"}}}):
                resp, code = comiclist.get_comics_data("u1", 1, c="不存在分类")
                self.assertEqual(code, 200)
                self.assertEqual(resp.get_json()["data"]["comics"]["total"], 0)

            lrr_payload = {"data": [{"arcid": "a1", "title": "T1", "pagecount": 10, "tags": ""}], "recordsFiltered": 1}
            db_map = {"a1": {"id": "a1", "title": "T1", "author": "A", "viewsCount": 1, "likesCount": 2, "epsCount": 1, "finished": 1, "categories": '["无H"]'}}
            with patch("lib.ModeSwitch.GetMode", return_value="sfw"), \
                 patch("lib.comiclist.load_config", return_value={"categories": {}, "SFW_categories": {"无H": {"lrr_id": "SET_1"}}}), \
                 patch("lib.api.search_archives", return_value=lrr_payload) as mock_search, \
                 patch("lib.db.get_comics_info_batch", return_value=db_map) as mock_batch, \
                 patch("lib.db.get_comic_info") as mock_single:
                resp, code = comiclist.get_comics_data("u1", 1, t="女:黑丝")
                self.assertEqual(code, 200)
                sent_params = mock_search.call_args[0][0]
                self.assertNotIn("sortby", sent_params)
                self.assertEqual(sent_params["filter"], "无H$, 女性:黑丝$")
                mock_batch.assert_called_once_with(["a1"])
                mock_single.assert_not_called()

            with patch("lib.ModeSwitch.GetMode", return_value="sfw"), \
                 patch("lib.comiclist.load_config", return_value={"categories": {}, "SFW_categories": {"SFW键": {"lrr_id": "SET_SFW", "title": "无H显示"}, "空ID": {"lrr_id": "null", "title": "无ID分类"}}}), \
                 patch("lib.api.search_archives", return_value=lrr_payload) as mock_search, \
                 patch("lib.db.get_comics_info_batch", return_value=db_map):
                resp, code = comiclist.get_comics_data("u1", 1, c="无H显示")
                self.assertEqual(code, 200)
                sent_params = mock_search.call_args[0][0]
                self.assertEqual(sent_params["category"], "SET_SFW")
                self.assertNotIn("filter", sent_params)

                resp2, code2 = comiclist.get_comics_data("u1", 1, c="无ID分类")
                self.assertEqual(code2, 200)
                sent_params2 = mock_search.call_args[0][0]
                self.assertNotIn("category", sent_params2)
                self.assertEqual(sent_params2["filter"], "无H$")

            with patch("lib.ModeSwitch.GetMode", return_value="nsfw"), \
                 patch("lib.comiclist.load_config", return_value={"categories": {"生肉": {"lrr_id": "SET_RAW", "title": "同人"}}, "SFW_categories": {}}), \
                 patch("lib.api.search_archives", return_value=lrr_payload) as mock_search, \
                 patch("lib.db.get_comics_info_batch", return_value=db_map):
                resp, code = comiclist.get_comics_data("u1", 1, c="同人")
                self.assertEqual(code, 200)
                self.assertEqual(mock_search.call_args[0][0]["category"], "SET_RAW")

    def test_search_uses_records_filtered_and_batch(self):
        with pb_app.PicaBridge.app_context():
            lrr_payload = {
                "data": [{"arcid": "a1", "title": "T1", "pagecount": 12}],
                "recordsTotal": 999,
                "recordsFiltered": 25,
            }
            db_map = {"a1": {"id": "a1", "title": "T1", "author": "Au", "viewsCount": 3, "likesCount": 1, "epsCount": 1, "finished": 1, "categories": '["同人"]'}}
            with patch("lib.ModeSwitch.GetMode", return_value="sfw"), \
                 patch("lib.search.load_config", return_value={"categories": {}, "SFW_categories": {}}), \
                 patch("lib.api.search_archives", return_value=lrr_payload) as mock_search, \
                 patch("lib.db.get_comics_info_batch", return_value=db_map):
                resp, code = search.search_comic("a&b", "dd", [], page=1, user_id="u1")
                self.assertEqual(code, 200)
                body = resp.get_json()["data"]["comics"]
                self.assertEqual(body["total"], 25)
                self.assertEqual(body["pages"], 2)
                self.assertEqual(mock_search.call_args[0][0]["filter"], "无H$, *a&b")

            with patch("lib.ModeSwitch.GetMode", return_value="nsfw"), \
                 patch("lib.search.load_config", return_value={"categories": {"生肉": {"lrr_id": "SET_RAW", "title": "同人"}}, "SFW_categories": {}}), \
                 patch("lib.api.search_archives", return_value=lrr_payload) as mock_search, \
                 patch("lib.db.get_comics_info_batch", return_value=db_map):
                resp, code = search.search_comic("k", "dd", ["同人"], page=1, user_id="u1")
                self.assertEqual(code, 200)
                self.assertEqual(mock_search.call_args[0][0]["category"], "SET_RAW")

    def test_leaderboard_preserves_windows_uses_batch_and_filters_sfw(self):
        leaderboard.clear_leaderboard_cache()
        now = int(time.time())
        archives = [
            {"arcid": "c_5d", "tags": "重新分类:无H"},
            {"arcid": "c_15d", "tags": "女性:黑丝"},
            {"arcid": "c_40d", "tags": "女性:黑丝"},
        ]
        comics_map = {
            "c_5d": {"id": "c_5d", "title": "5d", "author": "A", "viewsCount": 10, "likesCount": 1, "pagesCount": 24, "epsCount": 1, "finished": 1, "categories": '["无H"]', "viewed_at": json.dumps([now - 5 * 86400])},
            "c_15d": {"id": "c_15d", "title": "15d", "author": "B", "viewsCount": 50, "likesCount": 2, "pagesCount": 36, "epsCount": 1, "finished": 1, "categories": '["同人"]', "viewed_at": json.dumps([now - 15 * 86400])},
            "c_40d": {"id": "c_40d", "title": "40d", "author": "C", "viewsCount": 200, "likesCount": 3, "pagesCount": 48, "epsCount": 1, "finished": 1, "categories": '["同人"]', "viewed_at": json.dumps([now - 40 * 86400])},
        }
        with pb_app.PicaBridge.app_context(), \
             patch("lib.api.get_all_archives", return_value=archives), \
             patch("lib.db.get_comics_info_batch", return_value=comics_map) as mock_batch, \
             patch("lib.db.get_comic_info") as mock_single:
            # H24 = 近7天
            resp_h24, _ = leaderboard.get_comic_leaderboard("H24")
            ids_h24 = [c["_id"] for c in resp_h24.get_json()["data"]["comics"]]
            self.assertEqual(ids_h24, ["c_5d"])
            self.assertEqual(resp_h24.get_json()["data"]["comics"][0]["pagesCount"], 24)
            self.assertEqual(mock_batch.call_args.kwargs.get("include_viewed_at"), True)

            # D7 = 近30天
            resp_d7, _ = leaderboard.get_comic_leaderboard("D7")
            ids_d7 = [c["_id"] for c in resp_d7.get_json()["data"]["comics"]]
            self.assertEqual(set(ids_d7), {"c_5d", "c_15d"})
            self.assertEqual(mock_batch.call_args.kwargs.get("include_viewed_at"), True)

            # D30 = 历史总计（不拉取 viewed_at）
            resp_d30, _ = leaderboard.get_comic_leaderboard("D30")
            ids_d30 = [c["_id"] for c in resp_d30.get_json()["data"]["comics"]]
            self.assertEqual(ids_d30, ["c_40d", "c_15d", "c_5d"])
            self.assertEqual(mock_batch.call_args.kwargs.get("include_viewed_at"), False)

            # SFW 用户请求 D30 仅保留 SFW 漫画
            with patch("lib.ModeSwitch.GetMode", return_value="sfw"), \
                 patch("lib.leaderboard.load_config", return_value={"SFW_categories": {"无H": {"rule": [1, "重新分类:无H"]}}}):
                resp_sfw, _ = leaderboard.get_comic_leaderboard("D30", user_id="u_sfw")
                ids_sfw = [c["_id"] for c in resp_sfw.get_json()["data"]["comics"]]
                self.assertEqual(ids_sfw, ["c_5d"])

            mock_single.assert_not_called()

        # 未携带 JWT 访问排行榜应被 401 拒绝
        client = pb_app.PicaBridge.test_client()
        self.assertEqual(client.get("/comics/leaderboard?tt=D30").status_code, 401)
        self.assertEqual(client.get("/comics/knight-leaderboard").status_code, 401)

    def test_leaderboard_rejects_invalid_tt_and_tolerates_bad_timestamps(self):
        leaderboard.clear_leaderboard_cache()
        with pb_app.PicaBridge.app_context(), \
             patch("lib.api.get_all_archives") as mock_all:
            for bad_tt in (None, "", "invalid_1", "H12"):
                resp, code = leaderboard.get_comic_leaderboard(bad_tt)
                self.assertEqual(code, 400)
            mock_all.assert_not_called()
            self.assertEqual(leaderboard._lb_cache, {})

        now = int(time.time())
        with pb_app.PicaBridge.app_context(), \
             patch("lib.api.get_all_archives", return_value=[{"arcid": "c_bad"}]), \
             patch("lib.db.get_comics_info_batch", return_value={
                 "c_bad": {
                     "id": "c_bad", "title": "T", "author": "A", "viewsCount": 2,
                     "likesCount": 0, "pagesCount": 10, "epsCount": 1, "finished": 1,
                     "categories": "[]", "viewed_at": json.dumps([now - 60, "bad", None]),
                 }
             }):
            resp, code = leaderboard.get_comic_leaderboard("H24")
            self.assertEqual(code, 200)
            self.assertEqual(resp.get_json()["data"]["comics"][0]["leaderboardCount"], 1)

    def test_knight_leaderboard_handles_null_avatar(self):
        leaderboard.clear_leaderboard_cache()
        top_users = [{
            "id": "u1", "gender": "m", "name": "Admin", "description": "", "title": "管理员",
            "verified": 0, "exp": 100, "level": 5, "characters": '["official"]',
            "role": "knight", "avatar": None, "frame": None,
        }]
        with pb_app.PicaBridge.app_context(), \
             patch("lib.api.search_archives", return_value={"recordsTotal": 42}), \
             patch("lib.db.get_top_users_by_exp", return_value=top_users):
            resp, code = leaderboard.get_knight_leaderboard()
            self.assertEqual(code, 200)
            users = resp.get_json()["data"]["users"]
            self.assertEqual(users[0]["comicsUploaded"], 42)
            self.assertEqual(users[0]["avatar"]["path"], "")

    def test_recommendations_pass_sfw_only(self):
        with pb_app.PicaBridge.app_context(), \
             patch("lib.ModeSwitch.GetMode", return_value="sfw"), \
             patch("lib.db.get_recommend_comics", return_value=[]) as mock_rec, \
             patch("lib.db.get_user_recommend_comics", return_value=[]) as mock_user_rec, \
             patch("lib.db.get_comics_info_batch", return_value={}):
            comiclist.get_recommendation_comics("c1", user_id="u_sfw")
            mock_rec.assert_called_once_with("c1", 10, sfw_only=True)

            comiclist.get_collections_comics("u_sfw")
            mock_user_rec.assert_called_once_with("u_sfw", 4, sfw_only=True)


class TestUserCommentsAndConcurrency(unittest.TestCase):
    def test_userinfo_empty_favourites_and_atomic_punch_in(self):
        user_row = {
            "id": "u1", "email": "e1", "name": "n1",
            "birthday": date(2000, 1, 1), "createdate": datetime(2025, 1, 1, 0, 0, 0),
            "gender": "m", "description": "hi", "title": "t", "verified": 0,
            "exp": 10, "level": 1, "characters": '["official"]', "avatar": None, "favourite": None,
        }
        with pb_app.PicaBridge.app_context(), \
             patch("lib.db.get_user_info", return_value=user_row), \
             patch("lib.db.get_users_isPunched", return_value=0):
            resp_info, code_info = userinfo.user_info("u1")
            self.assertEqual(code_info, 200)
            self.assertFalse(resp_info.get_json()["data"]["user"]["isPunched"])
            self.assertEqual(resp_info.get_json()["data"]["user"]["characters"], ["official"])

            resp_fav, code_fav = userinfo.get_favourite_comics("u1", 1, "dd")
            self.assertEqual(code_fav, 200)
            self.assertEqual(resp_fav.get_json()["data"]["comics"]["total"], 0)

        with pb_app.PicaBridge.app_context(), \
             patch("lib.db.punch_in_user_atomic", return_value="not_found"):
            resp_punch, code_punch = userinfo.punch_in("missing")
            self.assertEqual(code_punch, 404)

        # 原子签到逻辑验证：首次 rowcount=1，同日二次 rowcount=0
        c1 = FakeConnection(FakeCursor(rowcount=1))
        c2 = FakeConnection(FakeCursor(fetchone_results=[(1,)], rowcount=0))
        with patch("lib.db.get_db_connection", side_effect=[c1, c2]):
            self.assertEqual(db.punch_in_user_atomic("u1", 1000, 1005), "punched")
            self.assertTrue(c1.committed)
            self.assertEqual(db.punch_in_user_atomic("u1", 1000, 1006), "already")

        with pb_app.PicaBridge.app_context(), \
             patch("lib.db.get_users_isPunched", return_value=0), \
             patch("lib.ModeSwitch.GetMode", return_value="nsfw"):
            resp_init, code_init = initplatform.init("android", "u1")
            self.assertEqual(code_init, 200)
            self.assertFalse(resp_init.get_json()["data"]["isPunched"])

    def test_upload_avatar_precheck_extension_and_cleanup(self):
        # 超大 Base64 在解码前拦截，不触发 b64decode
        oversized_payload = "data:image/png;base64," + ("A" * (userinfo.MAX_AVATAR_B64_LEN + 10))
        with patch("lib.userinfo.base64.b64decode") as mock_dec:
            resp, code = userinfo.upload_avatar("u1", oversized_payload)
            self.assertEqual(code, 400)
            mock_dec.assert_not_called()

        # 合法 PNG 写出 .png 并删除旧头像
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        b64_png = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
        with tempfile.TemporaryDirectory() as tmpdir:
            avatar_dir = os.path.join(tmpdir, "web", "assets", "img", "avatar")
            os.makedirs(avatar_dir, exist_ok=True)
            old_file = os.path.join(avatar_dir, "u1_old.jpg")
            with open(old_file, "wb") as f:
                f.write(b"old")

            conn = FakeConnection(FakeCursor(fetchone_results=[{"avatar": "https://pica.example.com/assets/img/avatar/u1_old.jpg"}]))
            fake_userinfo_file = os.path.join(tmpdir, "lib", "userinfo.py")
            with patch("lib.userinfo.__file__", fake_userinfo_file), \
                 patch("lib.db.get_db_connection", return_value=conn):
                res = userinfo.upload_avatar("u1", b64_png)
                self.assertEqual(res["code"], 200)
                self.assertTrue(conn.committed)
                self.assertFalse(os.path.exists(old_file))
                remaining = os.listdir(avatar_dir)
                self.assertEqual(len(remaining), 1)
                self.assertTrue(remaining[0].endswith(".png"))

    def test_comicinfo_null_creator_avatar(self):
        comic_row = {
            "id": "c1", "creator": "u1", "title": "Comic", "description": "desc",
            "author": "Au", "chineseTeam": "", "categories": '["同人"]', "tags": '["女:黑丝"]',
            "pagesCount": 10, "epsCount": 1, "finished": 1, "updated_at": 1700000000,
            "created_at": 1700000000, "allowDownload": 0, "allowComment": 1,
            "viewsCount": 1, "likesCount": 0, "commentsCount": 0,
        }
        creator_row = {
            "id": "u1", "name": "Admin", "gender": "m", "exp": 1, "level": 1,
            "role": "knight", "verified": 0, "characters": '["official"]', "title": "t", "avatar": None,
        }
        with patch("lib.db.plus_comic_viewsCount", return_value=1), \
             patch("lib.db.get_comic_info", return_value=comic_row), \
             patch("lib.db.get_user_info", return_value=creator_row), \
             patch("lib.db.is_like_comic", return_value=False), \
             patch("lib.db.is_favourite_comic", return_value=False):
            res = comicinfo.get_comic_info("c1", "u1")
            self.assertEqual(res["data"]["comic"]["_creator"]["avatar"]["path"], "")

    def test_comment_pagination_and_single_increment(self):
        main_rows = [
            {"id": f"cm{i}", "comic_id": "c1", "user_id": "u1", "content": "hi", "created_at": 1700000000, "likesCount": 0, "commentsCount": 0, "isTop": 0, "hide": 0}
            for i in range(20)
        ]
        cursor = FakeCursor(fetchall_results=[[], main_rows], fetchone_results=[{"total": 25}])
        conn = FakeConnection(cursor)

        def assert_conn_closed_users(*args, **kwargs):
            self.assertTrue(conn.closed)
            return {"u1": {"id": "u1", "name": "U", "avatar": None, "characters": "[]"}}

        def assert_conn_closed_likes(*args, **kwargs):
            self.assertTrue(conn.closed)
            return {"cm0"}

        with patch("lib.db.get_db_connection", return_value=conn), \
             patch("lib.db.get_users_info_batch", side_effect=assert_conn_closed_users), \
             patch("lib.db.get_user_like_comments_set", side_effect=assert_conn_closed_likes):
            res = comment.load_comments("c1", 1, "u1")
            self.assertEqual(res["data"]["comments"]["total"], 25)
            self.assertEqual(res["data"]["comments"]["pages"], 2)
            self.assertTrue(res["data"]["comments"]["docs"][0]["isLiked"])
            self.assertFalse(res["data"]["comments"]["docs"][1]["isLiked"])
            self.assertIn("COALESCE(hideTop, 0) = 0", cursor.executed[1][0])
            self.assertIn("COALESCE(hideTop, 0) = 0", cursor.executed[2][0])

        child_cursor = FakeCursor(
            fetchall_results=[[{"id": "ch1", "comic_id": "c1", "user_id": "u1", "content": "r", "created_at": 1700000000, "likesCount": 0, "commentsCount": 0, "isTop": 0, "hide": 0}]],
            fetchone_results=[{"total": 1}],
        )
        child_conn = FakeConnection(child_cursor)

        def assert_child_closed(*args, **kwargs):
            self.assertTrue(child_conn.closed)
            return {"u1": {"id": "u1", "name": "U", "avatar": None, "characters": "[]"}}

        with patch("lib.db.get_db_connection", return_value=child_conn), \
             patch("lib.db.get_users_info_batch", side_effect=assert_child_closed), \
             patch("lib.db.get_user_like_comments_set", return_value=set()):
            res_child = comment.load_child_comments("cm0", 1, "u1")
            self.assertEqual(res_child["code"], 200)
            self.assertEqual(res_child["data"]["comments"]["total"], 1)

        post_cursor = FakeCursor()
        post_conn = FakeConnection(post_cursor)
        with patch("lib.db.get_db_connection", return_value=post_conn):
            res = comment.post_comment("c1", "u1", {"content": "hello"})
            self.assertEqual(res["code"], 200)
            self.assertEqual(len(post_cursor.executed), 2)
            self.assertTrue(post_conn.committed)

    def test_commands_no_nested_connection_and_error_handling(self):
        # Category.AutoCategory 在调用 db.initcomic 前不应持有外层未关闭连接
        cat_conn = FakeConnection(FakeCursor())
        mock_meta_resp = MagicMock()
        mock_meta_resp.json.return_value = {"pagecount": 10, "tags": "女性:黑丝"}
        mock_meta_resp.raise_for_status.return_value = None

        with patch("lib.db.get_user_characters", return_value=["official"]), \
             patch("lib.Command.Category.api._session.get", return_value=mock_meta_resp), \
             patch("lib.Command.Category.match_categories", return_value=["短篇"]), \
             patch("lib.db.comic_exists", return_value=False), \
             patch("lib.db.initcomic", return_value=True) as mock_init, \
             patch("lib.db.get_db_connection", return_value=cat_conn):
            res = cmd_category.run("c1", "u1", "auto")
            self.assertTrue(res["status"])
            mock_init.assert_called_once_with("c1")
            self.assertTrue(cat_conn.committed)
            self.assertTrue(cat_conn.closed)

        # AutoinitComic_all 批量查重且不嵌套连接
        mock_all_resp = MagicMock()
        mock_all_resp.json.return_value = [{"arcid": "a1"}, {"arcid": "a2"}, {"arcid": "a1"}]
        mock_all_resp.raise_for_status.return_value = None
        with patch("lib.Command.initComic.api._session.get", return_value=mock_all_resp), \
             patch("lib.db.get_comics_info_batch", return_value={"a1": {"id": "a1"}}) as mock_batch, \
             patch("lib.db.initcomic", return_value=True) as mock_init:
            res_all = cmd_init_comic.AutoinitComic_all()
            self.assertTrue(res_all["status"])
            mock_batch.assert_called_once_with(["a1", "a2"])
            mock_init.assert_called_once_with("a2")

        # AutoinitComicInfoFULL 无效 JSON 不应误报为“无效的页码格式”
        bad_json_resp = MagicMock()
        bad_json_resp.raise_for_status.return_value = None
        bad_json_resp.json.side_effect = json.JSONDecodeError("bad", "", 0)
        with patch("lib.Command.initComic.api._session.get", return_value=bad_json_resp):
            res_full = cmd_init_comic.AutoinitComicInfoFULL("5822a6e3ad7ede654696e482", "u1", "1")
            self.assertFalse(res_full["status"])
            self.assertIn("API请求失败", res_full["data"])
            res_bad_id = cmd_init_comic.AutoinitComicInfoFULL("5822a6e3ad7ede654696e482", "u1", "../bad_id_long")
            self.assertFalse(res_bad_id["status"])
            self.assertIn("无效", res_bad_id["data"])

    def test_mode_change_normalizes_lowercase_and_db_for_update(self):
        mode_cursor = FakeCursor()
        mode_conn = FakeConnection(mode_cursor)
        with patch("lib.db.get_db_connection", return_value=mode_conn):
            res = cmd_mode_change.run("5822a6e3ad7ede654696e482", "u1", " SFW ")
            self.assertTrue(res["status"])
            self.assertEqual(mode_cursor.executed[0][1], ("sfw", "u1"))

        like_cursor = FakeCursor(fetchone_results=[{"like": "[]"}])
        like_conn = FakeConnection(like_cursor)
        with patch("lib.db.get_db_connection", return_value=like_conn):
            action = db.toggle_like_comic("u1", "c1")
            self.assertEqual(action, "like")
            self.assertIn("FOR UPDATE", like_cursor.executed[0][0])
            self.assertIn("COALESCE(likesCount, 0)", like_cursor.executed[1][0])
            self.assertTrue(like_conn.committed)

        unlike_cursor = FakeCursor(fetchone_results=[{"like": '["c1"]'}])
        unlike_conn = FakeConnection(unlike_cursor)
        with patch("lib.db.get_db_connection", return_value=unlike_conn):
            action_unlike = db.toggle_like_comic("u1", "c1")
            self.assertEqual(action_unlike, "unlike")
            self.assertIn("GREATEST(COALESCE(likesCount, 0) - 1, 0)", unlike_cursor.executed[1][0])
            self.assertTrue(unlike_conn.committed)

    def test_sync_comics_metadata_batch_uses_single_connection_and_executemany(self):
        cursor = FakeCursor()
        conn = FakeConnection(cursor)
        comics = [
            {"arcid": "a1", "title": "T1", "pagecount": 10, "tags": "artist:Au1, 女性:黑丝"},
            {"arcid": "a2", "title": "T2", "pagecount": 120, "tags": "artist:Au2, 重新分类:无H"},
        ]
        with patch("lib.comic_utils.load_config", return_value={"categories": {"无H": {"rule": [1, "重新分类:无H"]}}}) as mock_cfg, \
             patch("lib.db.get_db_connection", return_value=conn) as mock_conn:
            ok = db.sync_comics_metadata_batch(comics)
            self.assertTrue(ok)
            mock_cfg.assert_called_once()
            mock_conn.assert_called_once()
            self.assertEqual(len(cursor.executemany_calls), 1)
            self.assertEqual(len(cursor.executemany_calls[0][1]), 2)
            self.assertTrue(conn.committed)
            self.assertTrue(conn.closed)

    def test_plus_comic_views_count_mariadb_compatible_trim(self):
        # 1) <= 1000 条记录时仅预检长度，不加 FOR UPDATE 锁
        cursor_small = FakeCursor(fetchone_results=[{"cnt": 500}], rowcount=1)
        conn_small = FakeConnection(cursor_small)
        with patch("lib.db.get_db_connection", return_value=conn_small), \
             patch("lib.db.random.randint", return_value=1):
            self.assertEqual(db.plus_comic_viewsCount("c1"), 1)
            self.assertEqual(len(cursor_small.executed), 2)
            self.assertNotIn("to last", cursor_small.executed[1][0])
            self.assertTrue(conn_small.committed)
            self.assertTrue(conn_small.closed)

        # 2) > 1000 条记录时加 FOR UPDATE 锁并在 Python 中裁剪至最近 1000 条
        timestamps = list(range(1050))
        cursor_trim = FakeCursor(
            fetchone_results=[{"cnt": 1050}, {"viewed_at": json.dumps(timestamps)}],
            rowcount=1,
        )
        conn_trim = FakeConnection(cursor_trim)
        with patch("lib.db.get_db_connection", return_value=conn_trim), \
             patch("lib.db.random.randint", return_value=1):
            self.assertEqual(db.plus_comic_viewsCount("c1"), 1)
            self.assertEqual(len(cursor_trim.executed), 4)
            self.assertIn("FOR UPDATE", cursor_trim.executed[2][0])
            trimmed_written = json.loads(cursor_trim.executed[3][1][0])
            self.assertEqual(len(trimmed_written), 1000)
            self.assertEqual(trimmed_written, list(range(50, 1050)))
            self.assertTrue(conn_trim.committed)
            self.assertTrue(conn_trim.closed)

        # 3) 清理阶段触发 MySQL/MariaDB 异常时仅回滚清理，不影响主浏览量提交
        class CleanupErrorCursor(FakeCursor):
            def execute(self, sql, params=None):
                super().execute(sql, params)
                if "JSON_LENGTH" in sql:
                    raise pymysql.err.OperationalError(4038, "cleanup error")

        conn_err = FakeConnection(CleanupErrorCursor(rowcount=1))
        with patch("lib.db.get_db_connection", return_value=conn_err), \
             patch("lib.db.random.randint", return_value=1):
            self.assertEqual(db.plus_comic_viewsCount("c1"), 1)
            self.assertTrue(conn_err.committed)
            self.assertTrue(conn_err.rolled_back)
            self.assertTrue(conn_err.closed)


class TestUpgraderAndStartup(unittest.TestCase):
    def test_upgrader_refreshes_version_on_fresh_install_and_ignores_1061(self):
        cursor = MagicMock()
        # 首次 get_current_version -> 0（表不存在），执行 picabridge.sql 后刷新 -> 2
        with patch("lib.upgrader.get_current_version", side_effect=[0, 2]), \
             patch("lib.upgrader._execute_sql_file") as mock_exec, \
             patch("lib.upgrader._discover_upgrades", return_value=[(2, "/tmp/2_indexes_and_security.sql")]), \
             patch("lib.upgrader.pymysql.connect") as mock_connect:
            mock_conn = MagicMock()
            mock_conn.cursor.return_value.__enter__.return_value = cursor
            mock_connect.return_value = mock_conn
            upgrader.run_startup({"db": {"host": "127.0.0.1", "user": "u", "name": "n"}})
            # 仅执行了 picabridge.sql，未重复执行版本 2 的升级脚本
            mock_exec.assert_called_once()
            self.assertEqual(mock_connect.call_args.kwargs["password"], "")

        # 幂等跳过 1061 错误，非幂等错误仍上抛
        with tempfile.NamedTemporaryFile("w", suffix=".sql", delete=False, encoding="utf-8") as tf:
            tf.write("CREATE INDEX idx_a ON t(a);\nCREATE INDEX idx_b ON t(b);")
            sql_path = tf.name
        try:
            mock_cur = MagicMock()
            mock_cur.execute.side_effect = [pymysql.err.OperationalError(1061, "Duplicate key name"), None]
            upgrader._execute_sql_file(mock_cur, sql_path, ignore_duplicate_ddl=True)
            self.assertEqual(mock_cur.execute.call_count, 2)

            mock_cur_fail = MagicMock()
            mock_cur_fail.execute.side_effect = pymysql.err.OperationalError(1064, "Syntax error")
            with self.assertRaises(pymysql.err.OperationalError):
                upgrader._execute_sql_file(mock_cur_fail, sql_path, ignore_duplicate_ddl=True)
        finally:
            os.remove(sql_path)

    def test_punchpica_import_tolerates_empty_config(self):
        orig_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "config.json"), "w", encoding="utf-8") as f:
                f.write("")
            os.chdir(tmpdir)
            try:
                import PunchPica
                importlib.reload(PunchPica)
                self.assertTrue(hasattr(PunchPica, "main"))
            finally:
                os.chdir(orig_cwd)


class TestVersionAndUpdateChannel(unittest.TestCase):
    def test_current_version_is_standard_three_part(self):
        self.assertEqual(VER, "0.7.7")

    def test_parse_version_order_legacy_and_prerelease(self):
        ordered = [
            "0.7.5",
            "0.7.51",
            "0.7.6",
            "0.7.7-alpha.1",
            "0.7.7-beta",
            "0.7.7-beta.1",
            "0.7.7-beta.2",
            "0.7.7-beta.10",
            "0.7.7-rc.1",
            "0.7.7",
            "0.7.8-beta.1",
            "0.7.8",
            "0.7.9",
            "0.7.10",
            "0.8.0",
            "1.0.0",
        ]
        parsed = [announcements._parse_version(v) for v in ordered]
        self.assertTrue(all(p is not None for p in parsed))
        for i in range(len(parsed) - 1):
            self.assertLess(parsed[i], parsed[i + 1], f"Expected {ordered[i]} < {ordered[i + 1]}")

        # 前缀、混写与构建元数据等价性
        self.assertEqual(announcements._parse_version("v0.7.51"), announcements._parse_version("0.7.5.1"))
        self.assertEqual(announcements._parse_version("V0.7.8-beta.1"), announcements._parse_version("0.7.8-beta1"))
        self.assertEqual(
            announcements._parse_version("v0.7.8-beta.1+build.42"),
            announcements._parse_version("0.7.8-beta.1"),
        )
        # 0.7.61 未发布，不做特例映射
        self.assertGreater(announcements._parse_version("0.7.61"), announcements._parse_version("0.7.7"))

        for bad in ("", "   ", None, 123, "nightly", "0.7.8-", "0.7.8-beta!", "0.7.8+"):
            self.assertIsNone(announcements._parse_version(bad), f"Expected None for {bad!r}")

    def test_fetch_github_update_respects_update_channel(self):
        def make_resp(releases):
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = releases
            return resp

        releases_payload = [
            {"tag_name": "v0.7.9-draft", "prerelease": True, "draft": True, "body": "draft"},
            {"tag_name": "v0.7.8-beta.1", "prerelease": True, "draft": False, "body": "beta notes"},
            {"tag_name": "v0.7.7", "prerelease": False, "draft": False, "body": "stable 0.7.7"},
            {"tag_name": "v0.7.51", "prerelease": False, "draft": False, "body": "legacy 0.7.51"},
        ]

        # 1) stable 通道（缺省默认）：0.7.7 跳过 beta 且不误报 0.7.51
        cache = {"announcement": None, "fetching": False, "last_check": 0, "channel": None}
        with patch.object(announcements, "_update_cache", cache), \
             patch("lib.announcements.get_cached_config", return_value={"SysConfig": {}}), \
             patch("lib.announcements.requests.get", return_value=make_resp(releases_payload)):
            announcements._fetch_github_update()
            self.assertIs(cache["announcement"], False)
            self.assertEqual(cache["channel"], "stable")

        # 2) stable 通道：当前 0.7.6 跳过顶部 beta，命中下方的 v0.7.7 正式版
        cache_old = {"announcement": None, "fetching": False, "last_check": 0, "channel": None}
        with patch.object(announcements, "_update_cache", cache_old), \
             patch.object(announcements, "VER", "0.7.6"), \
             patch("lib.announcements.get_cached_config", return_value={"SysConfig": {"UpdateChannel": "stable"}}), \
             patch("lib.announcements.requests.get", return_value=make_resp(releases_payload)):
            announcements._fetch_github_update()
            self.assertEqual(cache_old["announcement"]["id"], "update_0.7.7")
            self.assertEqual(cache_old["announcement"]["title"], "发现新版本! v0.7.7")

        # 3) stable 通道：即使 GitHub prerelease 标志未勾选，tag 带 -beta 后缀仍应跳过
        unmarked_beta = [{"tag_name": "v0.7.8-beta.1", "prerelease": False, "draft": False, "body": "unmarked"}]
        cache_unmarked = {"announcement": None, "fetching": False, "last_check": 0, "channel": None}
        with patch.object(announcements, "_update_cache", cache_unmarked), \
             patch("lib.announcements.get_cached_config", return_value={"SysConfig": {"UpdateChannel": "stable"}}), \
             patch("lib.announcements.requests.get", return_value=make_resp(unmarked_beta)):
            announcements._fetch_github_update()
            self.assertIs(cache_unmarked["announcement"], False)

        # 4) beta 通道：当前 0.7.7 能发现 v0.7.8-beta.1
        cache_beta = {"announcement": None, "fetching": False, "last_check": 0, "channel": None}
        with patch.object(announcements, "_update_cache", cache_beta), \
             patch("lib.announcements.get_cached_config", return_value={"SysConfig": {"UpdateChannel": "beta"}}), \
             patch("lib.announcements.requests.get", return_value=make_resp(releases_payload)):
            announcements._fetch_github_update()
            self.assertEqual(cache_beta["announcement"]["id"], "update_0.7.8-beta.1")
            self.assertEqual(cache_beta["announcement"]["title"], "发现新测试版! v0.7.8-beta.1")
            self.assertEqual(cache_beta["channel"], "beta")

        # 5) beta 通道：当前为 0.7.8-beta.1 时能发现正式版 v0.7.8
        stable_over_beta = [
            {"tag_name": "v0.7.8", "prerelease": False, "draft": False, "body": "0.7.8 release"},
            {"tag_name": "v0.7.8-beta.1", "prerelease": True, "draft": False, "body": "0.7.8 beta"},
        ]
        cache_upgrade = {"announcement": None, "fetching": False, "last_check": 0, "channel": None}
        with patch.object(announcements, "_update_cache", cache_upgrade), \
             patch.object(announcements, "VER", "0.7.8-beta.1"), \
             patch("lib.announcements.get_cached_config", return_value={"SysConfig": {"UpdateChannel": "beta"}}), \
             patch("lib.announcements.requests.get", return_value=make_resp(stable_over_beta)):
            announcements._fetch_github_update()
            self.assertEqual(cache_upgrade["announcement"]["id"], "update_0.7.8")
            self.assertEqual(cache_upgrade["announcement"]["title"], "发现新版本! v0.7.8")

        # 6) get_announcements：通道切换时隐藏旧通道缓存并触发异步刷新
        switched_cache = {
            "announcement": {"id": "update_0.7.8-beta.1", "title": "t", "content": "c", "thumb": "x.png"},
            "fetching": False,
            "last_check": time.time(),
            "channel": "beta",
        }
        with patch.object(announcements, "_update_cache", switched_cache), \
             patch.object(announcements, "config", {"announcements": {}}), \
             patch("lib.announcements.get_cached_config", return_value={"SysConfig": {"UpdateChannel": "stable"}}), \
             patch("lib.announcements._spawn") as mock_spawn:
            res = announcements.get_announcements(1)
            self.assertEqual(res["data"]["announcements"]["docs"], [])
            mock_spawn.assert_called_once_with(announcements._fetch_github_update)


if __name__ == "__main__":
    unittest.main()
