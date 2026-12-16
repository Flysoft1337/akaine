"""Full Arcaea 7.3.1 server configuration reference.

Copy `config.7.3.1.example.py` (minimal quickstart) or this file to `config.py`
and fill in your private credentials, SHA-256 pins, and public hostnames.
"""


class Config:
    # Bind address and WSGI mode (keep 127.0.0.1 behind nginx/Cloudflare)
    HOST = '127.0.0.1'
    PORT = 18080
    DEPLOY_MODE = 'waitress'
    USE_PROXY_FIX = False
    USE_CORS = False
    ENABLE_WEB_ADMIN = False
    # False 时旧的直连 /web 入口关闭，后台仅可通过 /portal/api/admin/web/ 访问（含本地隧道）。
    ENABLE_LEGACY_WEB_ADMIN = True
    ENABLE_PLAYER_PORTAL = False
    # Portal 公开曲库索引的进程内缓存秒数（0 = 关闭）。/portal/api/charts 原本每次请求
    # 都要对 best_score 做一次全量聚合再对 chart 全表算 CC，是门户唯一会在并发下
    # 退化的接口。数据写入（data_version）会立即失效，否则最多陈旧这么多秒。
    PORTAL_CHART_CACHE_TTL = 20
    # 公开且不区分登录态的目录接口（/charts、/leaderboard）允许 CDN 缓存的秒数（0 = 关闭）。
    # 门户默认仍是 private, no-store；仅在确实挂了反向代理/CDN 时建议保持开启。
    PORTAL_PUBLIC_API_CACHE_MAX_AGE = 20
    # 两次 PRAGMA optimize 的最小间隔（秒）；0 = 关闭。首次会建立 sqlite_stat1，
    # 之后由 SQLite 自己判断哪些索引值得重算。
    SQLITE_OPTIMIZE_INTERVAL = 21600
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024

    # Game API routing & client version policy
    GAME_API_PREFIX = '/'
    OLD_GAME_API_PREFIX = []
    ALLOW_APPVERSION = ['7.3.1']
    CLIENT_7_3_ENABLED = True

    # Required secrets (never commit config.py)
    USERNAME = '<SET_A_PRIVATE_ADMIN_USERNAME>'
    PASSWORD = '<SET_A_PRIVATE_ADMIN_PASSWORD>'
    SECRET_KEY = '<SET_A_RANDOM_SECRET_KEY>'
    API_TOKEN = ''

    # Content bundle & per-song download delivery
    BUNDLE_STRICT_MODE = True
    FRESH_INSTALL_APP_BUNDLE_OVERRIDES = {'7.3.1': '7.3.1.1'}
    BUNDLE_DOWNLOAD_LINK_PREFIX_APP_OVERRIDES = {'7.3.1': 'https://assets.example.com/bundle/'}
    BUNDLE_MANIFEST_7_3_SHA256 = ''
    SONGLIST_7_3_SHA256 = ''
    SONG_METADATA_7_3_SHA256 = ''
    DOWNLOAD_LINK_PREFIX_7_3_1 = 'https://api.example.com/download/'
    SONG_FILE_HASH_PRE_CALCULATE = False
    DOWNLOAD_FORBID_WHEN_NO_ITEM = True
    ALLOW_SCORE_WITH_NO_SONG = False

    # Protected R2 Worker signed asset URLs (secret loaded from .asset-signing.env)
    ASSET_SIGNING_ENABLED = False
    ASSET_SIGNED_PREFIX = 'https://assets.example.com/protected/songs/'
    ASSET_SIGNING_SECRET = ''
    ASSET_SIGNING_PROTECT_ALL_SONGS = False
    ASSET_SIGNING_SONG_IDS = []
    ASSET_SIGNED_TTL_AUDIO = 1800
    ASSET_SIGNED_TTL_CHART = 600

    # Dynamic pack catalogue (7.3.1)
    DYNAMIC_PACKS_ENABLED = True
    DYNAMIC_PACKS_7_3_NATIVE_ACCEPTED = True
    DYNAMIC_PACKS_FULL_CATALOG = True
    DYNAMIC_CLIENT_7_3_PACKLIST_PATH = './database/client_catalogs/7.3.1/packlist'
    DYNAMIC_CLIENT_7_3_PACKLIST_SHA256 = ''
    DYNAMIC_CLIENT_7_3_CATALOG_EPOCH = '7.3.1.1'

    # Progression, unlocks & account policies
    DEFAULT_MEMORIES = 67
    CHARACTER_FULL_UNLOCK = True
    WORLD_SONG_FULL_UNLOCK = True
    WORLD_SCENERY_FULL_UNLOCK = True
    SAVE_FULL_UNLOCK = True
    IS_APRILFOOLS = True
    LOGIN_DEVICE_NUMBER_LIMIT = 0
    ALLOW_SELF_ACCOUNT_DELETE = False

    # Auth rate limits
    GAME_LOGIN_RATE_LIMIT = '30/5 minutes'
    GAME_LOGIN_IP_RATE_LIMIT = '30/5 minutes'
    WEB_LOGIN_RATE_LIMIT = '10/5 minutes'
    API_LOGIN_RATE_LIMIT = '10/5 minutes'
    GAME_REGISTER_IP_RATE_LIMIT = '10/1 day'
    GAME_REGISTER_DEVICE_RATE_LIMIT = '3/1 day'

    # Optional Link Play room server (requires DNS-only link.example.com)
    SET_LINKPLAY_SERVER_AS_SUB_PROCESS = False
    LINKPLAY_HOST = ''
    LINKPLAY_UDP_PORT = 10900
    LINKPLAY_TCP_PORT = 10901
    LINKPLAY_AUTHENTICATION = ''
    LINKPLAY_DISPLAY_HOST = ''
    LINKPLAY_TCP_SECRET_KEY = ''
