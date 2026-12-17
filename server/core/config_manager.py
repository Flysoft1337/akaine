class Config:
    '''
    Default config
    '''

    HOST = '0.0.0.0'
    PORT = 80

    DEPLOY_MODE = 'waitress'
    USE_PROXY_FIX = False
    USE_CORS = False
    ENABLE_WEB_ADMIN = False
    # 是否允许旧的直连 /web/* 登录入口（不走门户鉴权体系）。
    # 设为 False 后，仅 /portal/api/admin/web/*（门户挂载，携带 portal.admin 标记）可访问后台，
    # 包括本地隧道直连 127.0.0.1:18080/web 也会返回 404。
    ENABLE_LEGACY_WEB_ADMIN = True
    ENABLE_PLAYER_PORTAL = False
    PORTAL_LOGIN_RATE_LIMIT = '15/5 minutes'
    PORTAL_RENDER_CACHE_DIR = ''
    PORTAL_CHART_CACHE_TTL = 20
    PORTAL_PUBLIC_API_CACHE_MAX_AGE = 20
    # 两次 PRAGMA optimize 的最小间隔（秒）。SQLite 官方建议在连接关闭或定期执行；
    # 本项目的连接是池化借用的，所以挂在写提交后按窗口触发。0 = 关闭。
    # 首次执行等价于一次完整 ANALYZE（建立 sqlite_stat1），之后只做增量。
    SQLITE_OPTIMIZE_INTERVAL = 21600
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024
    INSECURE_LOCAL_OAUTH_COMPAT_ENABLED = False

    SONG_FILE_HASH_PRE_CALCULATE = True

    GAME_API_PREFIX = ['/coldwind/35', '/union/601', '/steeptennis/40', '/']  # str | list[str]
    OLD_GAME_API_PREFIX = []  # str | list[str]

    ALLOW_APPVERSION = []  # list[str]
    CLIENT_7_3_ENABLED = False

    BUNDLE_STRICT_MODE = True
    BUNDLE_ASSETSET_PROFILES_ENABLED = False
    BUNDLE_ASSETSET_PROFILES = {}
    BUNDLE_ASSETSET_PROFILE_DEVICES = []
    DYNAMIC_PACKS_ENABLED = False
    DYNAMIC_PACKS_NATIVE_ACCEPTED = False
    DYNAMIC_PACKS_FULL_CATALOG = False
    DYNAMIC_CLIENT_PACKLIST_PATH = './database/client_catalogs/7.0.255/packlist'
    DYNAMIC_CLIENT_PACKLIST_SHA256 = ''
    DYNAMIC_CLIENT_CATALOG_EPOCH = ''
    DYNAMIC_PACKS_7_3_NATIVE_ACCEPTED = False
    DYNAMIC_CLIENT_7_3_PACKLIST_PATH = ''
    DYNAMIC_CLIENT_7_3_PACKLIST_SHA256 = ''
    DYNAMIC_CLIENT_7_3_CATALOG_EPOCH = ''
    DYNAMIC_CLIENT_HIDDEN_PACK_IDS = []
    DYNAMIC_PACK_ENTITLEMENT_EXPANSIONS = {}
    # When set, only a client with no content bundle receives this root bundle.
    # Every non-empty client bundle version receives no content bundle result.
    FRESH_INSTALL_ONLY_BUNDLE_VERSION = ''
    FRESH_INSTALL_DEVICE_BUNDLE_OVERRIDES = {}
    FRESH_INSTALL_APP_BUNDLE_OVERRIDES = {}
    BUNDLE_DOWNLOAD_LINK_PREFIX_APP_OVERRIDES = {}
    BUNDLE_REGISTRY_PATH = ''

    SET_LINKPLAY_SERVER_AS_SUB_PROCESS = True

    LINKPLAY_HOST = '0.0.0.0'
    LINKPLAY_UDP_PORT = 10900
    LINKPLAY_TCP_PORT = 10901
    LINKPLAY_AUTHENTICATION = ''
    LINKPLAY_DISPLAY_HOST = ''
    LINKPLAY_TCP_SECRET_KEY = ''

    SSL_CERT = ''
    SSL_KEY = ''

    IS_APRILFOOLS = True

    WORLD_RANK_MAX = 200
    HIDE_GLOBAL_RANK_USER_IDS = []

    AVAILABLE_MAP = []  # list[str]

    USERNAME = ''
    PASSWORD = ''

    SECRET_KEY = ''

    API_TOKEN = ''

    DOWNLOAD_LINK_PREFIX = ''  # http(s)://host(:port)/download/
    DOWNLOAD_LINK_PREFIX_7_0_255 = ''
    DOWNLOAD_LINK_PREFIX_7_3_1 = ''
    BUNDLE_MANIFEST_7_3_SHA256 = ''
    SONGLIST_7_3_SHA256 = ''
    SONG_METADATA_7_3_SHA256 = ''
    BUNDLE_DOWNLOAD_LINK_PREFIX = ''  # http(s)://host(:port)/bundle_download/

    ASSET_SIGNING_ENABLED = False
    ASSET_SIGNED_PREFIX = ''  # https://cdn.example.com/protected/songs/
    ASSET_SIGNING_SECRET = ''
    ASSET_SIGNING_PROTECT_ALL_SONGS = False
    ASSET_SIGNING_SONG_IDS = []  # list[str]
    ASSET_SIGNING_SONG_ALIASES = {}
    ASSET_SIGNED_TTL_AUDIO = 1800
    ASSET_SIGNED_TTL_CHART = 600

    DOWNLOAD_USE_NGINX_X_ACCEL_REDIRECT = False
    NGINX_X_ACCEL_REDIRECT_PREFIX = '/nginx_download/'
    BUNDLE_NGINX_X_ACCEL_REDIRECT_PREFIX = '/nginx_bundle_download/'

    DOWNLOAD_TIMES_LIMIT = 3000
    DOWNLOAD_TIME_GAP_LIMIT = 1000

    DOWNLOAD_FORBID_WHEN_NO_ITEM = False

    BUNDLE_DOWNLOAD_TIMES_LIMIT = '100/60 minutes'
    BUNDLE_DOWNLOAD_TIME_GAP_LIMIT = 3000

    LOGIN_DEVICE_NUMBER_LIMIT = 1
    ALLOW_LOGIN_SAME_DEVICE = False
    ALLOW_BAN_MULTIDEVICE_USER_AUTO = True

    ALLOW_SCORE_WITH_NO_SONG = True

    ALLOW_INFO_LOG = False
    ALLOW_WARNING_LOG = False

    DEFAULT_MEMORIES = 67
    PROGRESSION_ENABLED = False
    CLEAR_MEMORIES = 50
    FIRST_CLEAR_BONUS = 100

    UPDATE_WITH_NEW_CHARACTER_DATA = True

    CHARACTER_FULL_UNLOCK = True
    WORLD_SONG_FULL_UNLOCK = True
    WORLD_SCENERY_FULL_UNLOCK = True
    FREE_PACKS = []
    CUSTOM_PACK_UMBRELLA = 'akaine_fan_pack'
    CUSTOM_PACK_IDS = []
    CLIENT_VISIBLE_CUSTOM_PACK_IDS = []
    CLIENT_HIDDEN_PACK_IDS = []
    CLIENT_PACK_LIMIT = 62

    SAVE_FULL_UNLOCK = False

    ALLOW_SELF_ACCOUNT_DELETE = False

    # ------------------------------------------

    # You can change this to make another PTT mechanism.
    BEST30_WEIGHT = 1 / 40
    RECENT10_WEIGHT = 1 / 40

    INVASION_START_WEIGHT = 0.1
    INVASION_HARD_WEIGHT = 0.1

    MAX_FRIEND_COUNT = 50

    WORLD_MAP_FOLDER_PATH = './database/map/'
    SONG_FILE_FOLDER_PATH = './database/songs/'
    SONGLIST_FILE_PATH = './database/songs/songlist'
    CONTENT_BUNDLE_FOLDER_PATH = './database/bundle/'
    SQLITE_DATABASE_PATH = './database/arcaea_database.db'
    SQLITE_DATABASE_BACKUP_FOLDER_PATH = './database/backup/'
    DATABASE_INIT_PATH = './database/init/'
    SQLITE_LOG_DATABASE_PATH = './database/arcaea_log.db'
    SQLITE_DATABASE_DELETED_PATH = './database/arcaea_database_deleted.db'

    GAME_LOGIN_RATE_LIMIT = '30/5 minutes'
    GAME_LOGIN_IP_RATE_LIMIT = '30/5 minutes'
    WEB_LOGIN_RATE_LIMIT = '10/5 minutes'
    API_LOGIN_RATE_LIMIT = '10/5 minutes'
    GAME_REGISTER_IP_RATE_LIMIT = '10/1 day'
    GAME_REGISTER_DEVICE_RATE_LIMIT = '3/1 day'

    NOTIFICATION_EXPIRE_TIME = 3 * 60 * 1000


class ConfigManager:

    @staticmethod
    def load(config) -> None:
        for k, v in config.__dict__.items():
            if k.startswith('__') or k.endswith('__'):
                continue
            if hasattr(Config, k):
                setattr(Config, k, v)
