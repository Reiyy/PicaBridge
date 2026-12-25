import json
import jwt
import os

from flask import Flask
from flask import jsonify
from flask import request
from flask import redirect
from flask import make_response
from flask import send_file
from flask import send_from_directory
from functools import wraps
from loguru import logger
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from lib import account
from lib import announcements
from lib import banners
from lib import categories
from lib import comiclist
from lib import comicinfo
from lib import eps
from lib import comicorder
from lib import userinfo
from lib import leaderboard
from lib import initplatform
from lib import search
from lib import keywords
from lib import comment
from lib import PicaCommand
from lib import LaunchImage
from lib import ModeSwitch
from lib import log
from lib import Api
from lib import db
from lib.config_loader import get_cached_config

# 版本号
from lib import VER

# 读取 JSON 配置文件
def load_config():
    return get_cached_config()

config = load_config()

# 设置Log日志级别
is_debug = (config.get("SysConfig") or {}).get("Debug", False)
target_level = "DEBUG" if is_debug else "INFO"
log.init_logging(log_level=target_level)

# 启动Flask
PicaBridge = Flask(__name__, static_folder=None)
PicaBridge.config['MAX_CONTENT_LENGTH'] = 8 * 1024 * 1024  # 8MB

# web资源目录
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'web')

from werkzeug.middleware.proxy_fix import ProxyFix
_raw_wsgi_app = PicaBridge.wsgi_app
_proxy_wsgi_app = ProxyFix(_raw_wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

def _conditional_proxy_wsgi(environ, start_response):
    try:
        cfg = load_config() or {}
    except Exception:
        cfg = {}
    if (cfg.get("SysConfig") or {}).get("TrustProxy", False):
        return _proxy_wsgi_app(environ, start_response)
    return _raw_wsgi_app(environ, start_response)

PicaBridge.wsgi_app = _conditional_proxy_wsgi

# 速率限制
limiter = Limiter(
    app=PicaBridge,
    key_func=get_remote_address,
    default_limits=["200 per minute"],
    storage_uri="memory://"
)

# 全局异常处理
@PicaBridge.errorhandler(429)
def handle_429(e):
    return jsonify({"code": 429, "message": "太快了♡受不了惹~"}), 429

@PicaBridge.errorhandler(413)
def handle_413(e):
    return jsonify({"code": 413, "message": "请求数据过大（最大 8MB）"}), 413

LRR_URL = config.get('lrr_Api')
PICABRIDGE_URL = config.get('PicaBridge_URL')
URL_MAPPINGS = config.get("URL_Mappings", {})
DEFAULT_FILE_SERVER = next(iter(URL_MAPPINGS.values()), None)
JWT_KEY = config.get('JWT_KEY')
 
# JWT校验
def verify_token(token):
    try:
        cfg = load_config() or {}
    except Exception:
        cfg = {}
    jwt_key = cfg.get('JWT_KEY') or JWT_KEY
    if not jwt_key:
        return None
    try:
        payload = jwt.decode(token, jwt_key, algorithms=["HS256"])
        return payload
    except jwt.ExpiredSignatureError as e:
        logger.info("Token过期: {e}".format(e=e))
        return None
    except jwt.InvalidTokenError as e:
        logger.warning("Token无效: {e}".format(e=e))
        return None

# JWT验证装饰器
def jwt_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        auth_header = request.headers.get("authorization")

        if not auth_header or not auth_header.strip():
            logger.warning("未经授权的请求！缺少Authorization头")
            return jsonify({"code": 401, "error": "1005", "message": "unauthorized"}), 401
        
        token = auth_header.strip()
        jwt_payload = verify_token(token)
        if not jwt_payload:
            return jsonify({"code": 401, "error": "1005", "message": "invalid or expired"}), 401

        user_id = jwt_payload.get("user_id")
        if not user_id or not db.verify_user_token_state(user_id, jwt_payload.get("ph"), jwt_payload.get("iat")):
            return jsonify({"code": 401, "error": "1005", "message": "invalid or expired"}), 401
        
        # 把用户数据传递给被装饰的函数
        return f(*args, **kwargs, jwt_payload=jwt_payload)
    
    return decorated_function


# 管理员权限验证（仅允许 official 用户组）
def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        jwt_payload = kwargs.get("jwt_payload") or {}
        user_id = jwt_payload.get("user_id")
        if not user_id:
            return jsonify({"code": 401, "error": "1005", "message": "unauthorized"}), 401

        user_groups = db.get_user_characters(user_id)
        if not isinstance(user_groups, list) or "official" not in user_groups:
            logger.warning(f"非管理员用户 {user_id} 尝试访问管理接口: {request.path}")
            return jsonify({"code": 403, "error": "admin_required", "message": "需要管理员权限"}), 403

        return f(*args, **kwargs)

    return decorated_function

# 获取动态启动图
@PicaBridge.route('/GetLaunchImage', methods=['GET'])
def get_launch_image():
    user_name = request.args.get('user', default="")
    return LaunchImage.Get(user_name)

# 获取关键词屏蔽配置
@PicaBridge.route('/GetFilterKeywords', methods=['GET'])
def get_filter_keywords():
    user_name = request.args.get('user', default="")
    filter_keywords = config.get('FilterKeywords', {})

    return jsonify({
        "FilterKeywords": filter_keywords
    })

def _is_safe_rel_path(filepath):
    if not isinstance(filepath, str) or not filepath:
        return False
    if "\r" in filepath or "\n" in filepath or "\\" in filepath or "://" in filepath:
        return False
    if filepath.startswith("/"):
        return False
    if ".." in filepath.split("/"):
        return False
    return True

# 图片资源重定向
@PicaBridge.route('/static/<path:filepath>', methods=['GET'])
def static_redirect(filepath):
    if not _is_safe_rel_path(filepath):
        return jsonify({"code": 400, "message": "Invalid path"}), 400
    query_string = request.query_string.decode("utf-8", errors="ignore")
    if "\r" in query_string or "\n" in query_string:
        return jsonify({"code": 400, "message": "Invalid query"}), 400
    prefix = filepath.split("/")[0]  # 获取路径前缀
    # 查找是否有相应映射，如果没有使用默认域
    fileserver = URL_MAPPINGS.get(prefix, DEFAULT_FILE_SERVER)
    # 如果默认值也为空，返回错误
    if not fileserver:
        logger.warning("无匹配的前缀映射，请检查配置文件中的[URL_Mappings]配置！")
        return "无匹配的前缀映射", 500
    base = fileserver.rstrip("/")
    # 如果存在查询参数，带上查询参数
    if query_string:
        return redirect(f"{base}/{filepath}?{query_string}", code=302)

    return redirect(f"{base}/{filepath}", code=302)

# LRR档案图像重定向
@PicaBridge.route('/static/lrr_img/<path:filepath>', methods=['GET'])
def comic_redirect_route(filepath):
    if not _is_safe_rel_path(filepath):
        return jsonify({"code": 400, "message": "Invalid path"}), 400
    query_string = request.query_string.decode("utf-8", errors="ignore")
    if "\r" in query_string or "\n" in query_string:
        return jsonify({"code": 400, "message": "Invalid query"}), 400
    base = (LRR_URL or "").rstrip("/")
    target_url = f"{base}/{filepath}"
    if query_string:
        target_url = f"{target_url}?{query_string}"
    return redirect(target_url, code=302)

# 监听
# 监听init
@PicaBridge.route('/init', methods=['GET'])
def init_route():
    platform = request.args.get('platform')
    user_id = request.args.get('authorization') # 此处仅作为占位兼容原函数，不起实际作用
    # 如果platform为空，不需要JWT验证
    if platform is None:
        return initplatform.init(platform, user_id)
    return init_route_auth()

# 如果platform不为空，需要JWT验证
@jwt_required
def init_route_auth(jwt_payload):
    platform = request.args.get('platform')
    user_id = jwt_payload.get("user_id")

    return initplatform.init(platform, user_id)

# 监听点击救哔咔广告
@PicaBridge.route('/ad/android/cat', methods=['GET'])
def android_cat_route():
    response = make_response('<!DOCTYPE html><html><head><meta charSet="utf-8" class="next-head"/><title class="next-head">嗶咔廣告</title><meta name="viewport" content="initial-scale=1.0, width=device-width" class="next-head"/><style class="next-head">body {margin: 0}</style><link rel="preload" href="/assets/ad/clicktohelppica/js/pages/show.js" as="script"/><link rel="preload" href="/assets/ad/clicktohelppica/js/pages/_app.js" as="script"/><link rel="preload" href="/assets/ad/clicktohelppica/js/pages/_error.js" as="script"/><link rel="preload" href="/assets/ad/clicktohelppica/js/runtime/webpack-42652fa8b82c329c0559.js" as="script"/><link rel="preload" href="/assets/ad/clicktohelppica/js/chunks/commons.31d10eeff7ba6e9319c7.js" as="script"/><link rel="preload" href="/assets/ad/clicktohelppica/js/runtime/main-1b037b55b33d0a347283.js" as="script"/></head><body><div id="__next"><div data-reactroot=""><div style="width:100%"></div></div></div><script>__NEXT_DATA__ = {"props":{"pageProps":{}},"page":"/show","query":{"zoneId":"zone_233","location":"wakamoment"},"buildId":"nXBZRN9Bnol3egSoxUs8s"};__NEXT_LOADED_PAGES__=[];__NEXT_REGISTER_PAGE=function(r,f){__NEXT_LOADED_PAGES__.push([r, f])}</script><script async="" id="__NEXT_PAGE__/show" src="/assets/ad/clicktohelppica/js/pages/show.js"></script><script async="" id="__NEXT_PAGE__/_app" src="/assets/ad/clicktohelppica/js/pages/_app.js"></script><script async="" id="__NEXT_PAGE__/_error" src="/assets/ad/clicktohelppica/js/pages/_error.js"></script><script src="/assets/ad/clicktohelppica/js/runtime/webpack-42652fa8b82c329c0559.js" async=""></script><script src="/assets/ad/clicktohelppica/js/chunks/commons.31d10eeff7ba6e9319c7.js" async=""></script><script src="/assets/ad/clicktohelppica/js/runtime/main-1b037b55b33d0a347283.js" async=""></script></body></html>', 200)
    response.headers['Content-Type'] = 'text/html; charset=utf-8'
    response.headers['Access-Control-Allow-Origin'] = '*'
    return response

# 监听广告信息
@PicaBridge.route('/get-ad-zones', methods=['GET'])
def android_cat2_route():
    image = config.get('PicaBridge_URL', '') + config.get('AD_Help_Pica', {}).get('image', '')
    response_data = {
        "ads": [
            {
                "zoneId": "zone_233",
                "title": "LANraragi",
                "link": LRR_URL,
                "rawLink": LRR_URL,
                "image": image
            }
        ],
        "code": 200
    }
    return jsonify(response_data), 200

# 监听注册请求
@PicaBridge.route('/auth/register', methods=['POST'])
@limiter.limit("5 per hour")
def register_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"code": 400, "message": "Invalid JSON body"}), 400
    return account.Register(data)

# 监听登录请求
@PicaBridge.route('/auth/sign-in', methods=['POST'])
@limiter.limit("10 per minute")
def sign_in_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"code": 400, "message": "Invalid JSON body"}), 400
    return account.SignIn(data)

# 监听忘记密码请求
@PicaBridge.route('/auth/forgot-password', methods=['POST'])
@limiter.limit("3 per minute")
def forgot_password_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"code": 400, "message": "Invalid JSON body"}), 400
    return account.forgot_password(data)

# 监听重置密码请求
@PicaBridge.route('/auth/reset-password', methods=['POST'])
@limiter.limit("3 per minute")
def reset_password_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"code": 400, "message": "Invalid JSON body"}), 400
    return account.reset_password(data)

# 监听修改密码请求
@PicaBridge.route('/users/password', methods=['PUT'])
@jwt_required
def change_passwd_route(jwt_payload):
    user_id = jwt_payload.get("user_id")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"code": 400, "message": "Invalid JSON body"}), 400
    return account.ChangePasswd(user_id, data)

# 监听获取漫画封面请求
@PicaBridge.route('/static/thumbnail/<arcid>', methods=['GET'])
def handle_thumbnail_route(arcid):
    return comiclist.redirect_thumbnail(arcid)

# 监听获取漫画列表请求
@PicaBridge.route('/comics', methods=['GET'])
@jwt_required
def handle_comics_route(jwt_payload):
    user_id = jwt_payload.get("user_id")
    page = request.args.get('page', default=1, type=int)
    s = request.args.get('s', default=None, type=str)  # 排序标记
    c = request.args.get('c', default=None, type=str)  # 获取分类
    t = request.args.get('t', default=None, type=str)  # 获取标签
    a = request.args.get('a', default=None, type=str)  # 获取作者

    return comiclist.get_comics_data(user_id, page, s, c, t, a)

# 监听获取随机漫画请求
@PicaBridge.route('/comics/random', methods=['GET'])
@jwt_required
def handle_random_comics_route(jwt_payload):
    user_id = jwt_payload.get("user_id")

    return comiclist.get_random_comics(user_id)

# 监听公告消息请求
@PicaBridge.route('/announcements', methods=['GET'])
def announcements_route():
    page = request.args.get('page', default=1, type=int)
    return announcements.get_announcements(page)

# 监听横幅公告请求
@PicaBridge.route('/banners', methods=['GET'])
def banners_route():
    return banners.get_banners()

# 监听获取分类请求
@PicaBridge.route('/categories', methods=['GET'])
@jwt_required
def categories_route(jwt_payload):
    user_id = jwt_payload.get("user_id")
    return categories.get_categories(user_id)

# 监听获取漫画信息请求
@PicaBridge.route('/comics/<comic_id>', methods=['GET'])
@jwt_required
def comic_detail_route(comic_id, jwt_payload):
    user_id = jwt_payload.get("user_id")
    comic_info = comicinfo.get_comic_info(comic_id, user_id)
    if comic_info is None:
        logger.warning(f"未找到漫画: {comic_id}，该漫画是否已删除？请尝试和LRR数据同步！")
        return jsonify({"code": 404, "message": "Comic not found"}), 404
    return jsonify(dict(comic_info)), 200

# 监听获取漫画章节请求
@PicaBridge.route('/comics/<comic_id>/eps')
@jwt_required
def eps_route(jwt_payload, comic_id):
    page = request.args.get('page', 1, type=int)
    return eps.get_eps(comic_id, page)

# 监听获取漫画图片请求
@PicaBridge.route('/comics/<comic_id>/order/<int:order>/pages', methods=['GET'])
@jwt_required
def comic_pages_route(jwt_payload, comic_id, order):
    page = request.args.get('page', default=1, type=int)
    response = comicorder.get_pages(comic_id, page, order)
    if isinstance(response, dict) and response.get("code") in (400, 404, 500, 502):
        return jsonify(response), response["code"]
    return jsonify(response), 200

# 监听漫画收藏
@PicaBridge.route('/comics/<comic_id>/favourite', methods=['POST'])
@jwt_required
def favourite_comic_route(comic_id, jwt_payload):
    user_id = jwt_payload.get("user_id")
    if not user_id:
        logger.warning(f"JWT Token中缺失用户ID信息！")
        return jsonify({"code": 400, "message": "Missing user ID"}), 400

    return comicinfo.comic_favourite(user_id, comic_id)

# 监听漫画点赞
@PicaBridge.route('/comics/<comic_id>/like', methods=['POST'])
@jwt_required
def like_comic_route(comic_id, jwt_payload):
    user_id = jwt_payload.get("user_id")
    if not user_id:
        logger.warning(f"JWT Token中缺失用户ID信息！")
        return jsonify({"code": 400, "message": "Missing user ID"}), 400

    return comicinfo.comic_like(user_id, comic_id)

# 监听漫画排行榜
@PicaBridge.route('/comics/leaderboard', methods=['GET'])
@jwt_required
def get_leaderboard_route(jwt_payload):
    tt = request.args.get('tt')
    return leaderboard.get_comic_leaderboard(tt, jwt_payload.get("user_id"))

# 监听骑士排行榜
@PicaBridge.route('/comics/knight-leaderboard', methods=['GET'])
@jwt_required
def knight_leaderboard_route(jwt_payload):
    return leaderboard.get_knight_leaderboard()

# 监听个人中心
@PicaBridge.route('/users/profile', methods=['GET'])
@jwt_required
def user_profile_route(jwt_payload):
    user_id = jwt_payload.get("user_id")
    if not user_id:
        logger.warning(f"JWT Token中缺失用户ID信息！")
        return jsonify({"code": 400, "message": "Missing user ID"}), 400
    return userinfo.user_info(user_id)

# 监听收藏列表
@PicaBridge.route('/users/favourite', methods=['GET'])
@jwt_required
def favourite_comics_route(jwt_payload):
    user_id = jwt_payload.get("user_id")
    page = request.args.get('page', default=1, type=int)
    s = request.args.get('s', default=None, type=str)  # 排序标记
    if not user_id:
        logger.warning(f"JWT Token中缺失用户ID信息！")
        return jsonify({"code": 400, "message": "Missing user ID"}), 400
    return userinfo.get_favourite_comics(user_id, page, s)

# 监听用户资料
@PicaBridge.route('/users/<user_id>/profile', methods=['GET'])
@jwt_required
def get_user_profile_route(jwt_payload, user_id):
    return userinfo.get_user_profile(user_id)

# 监听用户简介修改
@PicaBridge.route('/users/profile', methods=['PUT'])
@jwt_required
def user_profile_put_route(jwt_payload):
    user_id = jwt_payload.get("user_id")
    if not user_id:
        logger.warning(f"JWT Token中缺失用户ID信息！")
        return jsonify({"code": 400, "message": "Missing user ID"}), 400
    json_data = request.get_json(silent=True)
    if isinstance(json_data, dict) and "slogan" in json_data:
        return userinfo.set_user_description(user_id, json_data)
    logger.warning(f"无效的用户简介数据！")
    return jsonify({"code": 400, "message": "Invalid data."}), 400

# 监听签到
@PicaBridge.route('/users/punch-in', methods=['POST'])
@jwt_required
def punch_in_route(jwt_payload):
    user_id = jwt_payload.get("user_id")
    return userinfo.punch_in(user_id)

# 监听头像上传
@PicaBridge.route('/users/avatar', methods=['PUT'])
@limiter.limit("5 per minute")
@jwt_required
def upload_user_avatar_route(jwt_payload):
    user_id = jwt_payload.get("user_id")
    if not user_id:
        logger.warning(f"JWT Token中缺失用户ID信息！")
        return jsonify({"code": 400, "message": "Missing user ID"}), 400
    data = request.get_json(silent=True)
    picdata = data.get('avatar') if isinstance(data, dict) else None
    if not picdata:
        logger.warning(f"无效的头像数据！")
        return jsonify({"code": 400, "message": "Avatar data is required."}), 400
    result = userinfo.upload_avatar(user_id, picdata)
    return result

# 监听搜索
@PicaBridge.route('/comics/advanced-search', methods=['POST'])
@limiter.limit("42 per minute")
@jwt_required
def handle_advanced_search_route(jwt_payload):
    user_id = jwt_payload.get("user_id")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    keyword = data.get('keyword', '')
    sort = data.get('sort', '')
    categories = data.get('categories', [])
    page = request.args.get('page', default=1, type=int)
    return search.search_comic(keyword, sort, categories, page, user_id)

# 监听获取常用标签
@PicaBridge.route('/keywords', methods=['GET'])
@jwt_required
def keywords_route(jwt_payload):
    user_id = jwt_payload.get("user_id")
    return keywords.get_keywords(user_id)

# 监听发布主评论
@PicaBridge.route('/comics/<comic_id>/comments', methods=['POST'])
@limiter.limit("42 per minute")
@jwt_required
def new_comment(comic_id, jwt_payload):
    user_id = jwt_payload.get("user_id")
    contentdata = request.get_json(silent=True)
    if not isinstance(contentdata, dict) or not isinstance(contentdata.get("content"), str) or not contentdata["content"].strip():
        return jsonify({"code": 400, "message": "Comment content is required"}), 400
    content = contentdata["content"]
    # 检查是否是命令
    if content.startswith("/"):
        # 调用命令处理函数
        return PicaCommand.run(comic_id, user_id, contentdata)
    # 普通评论处理
    return comment.post_comment(comic_id, user_id, contentdata)

# 监听获取漫画关联推荐
@PicaBridge.route('/comics/<comic_id>/recommendation', methods=['GET'])
@jwt_required
def recommendation(comic_id, jwt_payload):
    return comiclist.get_recommendation_comics(comic_id, jwt_payload.get("user_id"))

# 监听获取用户漫画推荐
@PicaBridge.route('/collections', methods=['GET'])
@jwt_required
def collections(jwt_payload):
    user_id = jwt_payload.get("user_id")
    return comiclist.get_collections_comics(user_id)

# 监听获取主评论列表
@PicaBridge.route('/comics/<comic_id>/comments', methods=['GET'])
@jwt_required
def get_comment_list(comic_id, jwt_payload):
    user_id = jwt_payload.get("user_id")
    page = request.args.get('page', default=1, type=int)
    return comment.load_comments(comic_id, page, user_id)

# 监听发布子评论
@PicaBridge.route('/comments/<parent_comment_id>', methods=['POST'])
@limiter.limit("42 per minute")
@jwt_required
def new_child_comment(parent_comment_id, jwt_payload):
    user_id = jwt_payload.get("user_id")
    childcontentdata = request.get_json(silent=True)
    if not isinstance(childcontentdata, dict) or not isinstance(childcontentdata.get("content"), str) or not childcontentdata["content"].strip():
        return jsonify({"code": 400, "message": "Comment content is required"}), 400
    return comment.post_child_comment(parent_comment_id, user_id, childcontentdata)

# 监听获取子评论列表
@PicaBridge.route('/comments/<parent_comment_id>/childrens', methods=['GET'])
@jwt_required
def get_child_comments_list(parent_comment_id, jwt_payload):
    user_id = jwt_payload.get("user_id")
    page = request.args.get('page', default=1, type=int)
    return comment.load_child_comments(parent_comment_id, page, user_id)
                             
# 监听漫画点赞
@PicaBridge.route('/comments/<comment_id>/like', methods=['POST'])
@jwt_required
def like_comment_route(comment_id, jwt_payload):
    user_id = jwt_payload.get("user_id")
    if not user_id:
        return jsonify({"code": 400, "message": "Missing user ID"}), 400
    return comment.like_comment(user_id, comment_id)

# 监听模式切换
@PicaBridge.route('/modeswitch', methods=['POST'])
@jwt_required
def modeswitch_route(jwt_payload):
    user_id = jwt_payload.get("user_id")
    mode = request.args.get('mode')
    return ModeSwitch.switch(user_id, mode)

# 监听小程序配置
@PicaBridge.route('/pica-apps', methods=['GET'])
@jwt_required
def pica_apps_route(jwt_payload):
    try:
        # 获取小程序配置
        apps = config.get("apps", [])
        result = {
            "code": 200,
            "message": "success",
            "data": {
                "apps": apps
            }
        }
        return result
    except Exception as e:
        logger.warning("获取小程序配置出错: {e}".format(e=e))
        return jsonify({"code": 500, "message": "获取小程序配置出错"}), 500

# web资源路由
# 监听assets路径
@PicaBridge.route('/assets/<path:filepath>', methods=['GET'])
def web_assets(filepath):
    return send_from_directory(os.path.join(WEB_DIR, 'assets'), filepath)

# 监听自定义资源路径
@PicaBridge.route('/diy/<path:filepath>', methods=['GET'])
def web_diy(filepath):
    return send_from_directory(os.path.join(WEB_DIR, 'diy'), filepath)

# 后台
@PicaBridge.route('/ui/', defaults={'path': ''})
@PicaBridge.route('/ui/<path:path>')
def web_ui(path):
    target = os.path.join(WEB_DIR, 'ui', path)
    if path and os.path.isfile(target):
        return send_from_directory(os.path.join(WEB_DIR, 'ui'), path)
    return send_from_directory(os.path.join(WEB_DIR, 'ui'), 'index.html')

# 哔咔桥API
# 初始化状态
@PicaBridge.route('/pbapi/init', methods=['GET'])
def pbapi_init_status():
    resp, code = Api.Config.init_status()
    return jsonify(resp), code

# 初始化配置
@PicaBridge.route('/pbapi/init', methods=['POST'])
@limiter.limit("3 per hour")
def pbapi_init():
    resp, code = Api.Config.init_config(request.get_json(silent=True))
    return jsonify(resp), code

# 测试数据库连接
@PicaBridge.route('/pbapi/init/test-db', methods=['POST'])
@limiter.limit("10 per minute")
def pbapi_test_db():
    resp, code = Api.Config.test_db_connection(request.get_json(silent=True))
    return jsonify(resp), code

# 读取配置
@PicaBridge.route('/pbapi/config', methods=['GET'])
@jwt_required
@admin_required
def pbapi_get_config(jwt_payload):
    mask = request.args.get('mask', 'true').lower() == 'true'
    resp, code = Api.Config.get_config(mask)
    return jsonify(resp), code

# 写入配置
@PicaBridge.route('/pbapi/config', methods=['PUT'])
@jwt_required
@admin_required
@limiter.limit("10 per minute")
def pbapi_set_config(jwt_payload):
    resp, code = Api.Config.set_config(request.get_json(silent=True))
    return jsonify(resp), code

# 备份配置
@PicaBridge.route('/pbapi/config/backup', methods=['POST'])
@jwt_required
@admin_required
@limiter.limit("3 per hour")
def pbapi_backup(jwt_payload):
    try:
        timestamp = __import__('datetime').datetime.now().strftime("%Y%m%d%H%M%S")
        return send_file('config.json', as_attachment=True, download_name='PicaBridge_bak_{}.json'.format(timestamp))
    except Exception as e:
        logger.error("创建配置备份失败: {e}".format(e=e))
        return jsonify({"code": 500, "message": "创建配置备份失败"}), 500

# 恢复配置
@PicaBridge.route('/pbapi/config/restore', methods=['POST'])
@jwt_required
@admin_required
@limiter.limit("3 per hour")
def pbapi_restore(jwt_payload):
    resp, code = Api.Config.restore(request.get_json(silent=True))
    return jsonify(resp), code

# 重启服务
@PicaBridge.route('/pbapi/restart', methods=['POST'])
@jwt_required
@admin_required
@limiter.limit("5 per minute")
def pbapi_restart(jwt_payload):
    resp, code = Api.Config.restart_service()
    return jsonify(resp), code

# 获取用户列表
@PicaBridge.route('/pbapi/users', methods=['GET'])
@jwt_required
@admin_required
def pbapi_get_users(jwt_payload):
    page = request.args.get('page', default=1, type=int)
    page_size = request.args.get('page_size', default=20, type=int)
    search = request.args.get('search', default=None, type=str)
    resp, code = Api.User.get_users(page, page_size, search)
    return jsonify(resp), code

# 获取用户详情
@PicaBridge.route('/pbapi/users/<user_id>', methods=['GET'])
@jwt_required
@admin_required
def pbapi_get_user(jwt_payload, user_id):
    resp, code = Api.User.get_user(user_id)
    return jsonify(resp), code

# 更新用户信息
@PicaBridge.route('/pbapi/users/<user_id>', methods=['PUT'])
@jwt_required
@admin_required
def pbapi_update_user(jwt_payload, user_id):
    resp, code = Api.User.update_user(
        user_id,
        request.get_json(silent=True),
        operator_id=jwt_payload.get('user_id')
    )
    return jsonify(resp), code

# 删除用户
@PicaBridge.route('/pbapi/users/<user_id>', methods=['DELETE'])
@jwt_required
@admin_required
def pbapi_delete_user(jwt_payload, user_id):
    resp, code = Api.User.delete_user(user_id, operator_id=jwt_payload.get('user_id'))
    return jsonify(resp), code

# 获取仪表盘状态信息
@PicaBridge.route('/pbapi/dashboard/status', methods=['GET'])
@jwt_required
@admin_required
def pbapi_get_dashboard_status(jwt_payload):
    resp, code = Api.Status.get_dashboard_status(jwt_payload.get('user_id'))
    return jsonify(resp), code

def main():
    print("PicaBridge 版本: {ver}".format(ver=VER))
    print("你正在运行调试模式！")
    print("如果这不是你想要的，请通过PunchPica.py运行！")
    # 启动 Flask
    print("正在启动Flask！")
    debug_host = os.environ.get("PICABRIDGE_DEBUG_HOST", "127.0.0.1")
    PicaBridge.run(debug=True, use_evalex=False, host=debug_host, port=7777)

if __name__ == "__main__":
    main()
