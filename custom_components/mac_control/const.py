DOMAIN = "mac_control"

CONF_HOST = "host"
CONF_PORT = "port"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_NAME = "name"
CONF_HOST_KEY = "host_key"
CONF_HOST_KEY_FINGERPRINT = "host_key_fingerprint"
CONF_PRLCTL_PATH = "prlctl_path"
CONF_SELECTED_APPS = "selected_apps"
CONF_APP_NAMES = "app_names"

CONF_SCAN_INTERVAL = "scan_interval"
CONF_CONNECT_TIMEOUT = "connect_timeout"
CONF_COMMAND_TIMEOUT = "command_timeout"
CONF_APP_QUIT_TIMEOUT = "app_quit_timeout"
CONF_TOTAL_TIMEOUT = "total_timeout"
CONF_PARALLELS_RECHECK_DELAY = "parallels_recheck_delay"

DEFAULT_PORT = 22
DEFAULT_SCAN_INTERVAL = 30
DEFAULT_CONNECT_TIMEOUT = 10
DEFAULT_COMMAND_TIMEOUT = 15
DEFAULT_APP_QUIT_TIMEOUT = 30
DEFAULT_TOTAL_TIMEOUT = 300
DEFAULT_PARALLELS_RECHECK_DELAY = 10
MIN_PARALLELS_RECHECK_DELAY = 10

PARALLELS_BUNDLE_ID = "com.parallels.desktop.console"
KEEPING_YOU_AWAKE_BUNDLE_ID = "info.marcel-dierkes.KeepingYouAwake"
AMPHETAMINE_BUNDLE_ID = "com.if.Amphetamine"
CLOSE_LAST_BUNDLE_IDS = frozenset({KEEPING_YOU_AWAKE_BUNDLE_ID, AMPHETAMINE_BUNDLE_ID})

OSASCRIPT_PATH = "/usr/bin/osascript"
LSAPPINFO_PATH = "/usr/bin/lsappinfo"
PGREP_PATH = "/usr/bin/pgrep"
PRLCTL_CANDIDATES = ("/usr/local/bin/prlctl", "/opt/homebrew/bin/prlctl")

OP_IDLE = "idle"
OP_RUNNING = "running"
OP_SUCCESS = "success"
OP_PARTIAL_SUCCESS = "partial_success"
OP_FAILED = "failed"
OP_TIMEOUT = "timeout"
OP_UNAVAILABLE = "unavailable"
OP_UNKNOWN = "unknown"

CONTROL_READY = "ready"
CONTROL_RUNNING = "running"
CONTROL_UNCERTAIN = "uncertain"
CONTROL_RECOVERING = "recovering"
VALID_CONTROL_STATES = frozenset(
    {CONTROL_READY, CONTROL_RUNNING, CONTROL_UNCERTAIN, CONTROL_RECOVERING}
)

APP_STATE_RUNNING = "running"
APP_STATE_STOPPED = "stopped"
APP_STATE_UNKNOWN = "unknown"
APP_STATE_NOT_INSTALLED = "not_installed"

VALID_APP_STATES = frozenset(
    {
        APP_STATE_RUNNING,
        APP_STATE_STOPPED,
        APP_STATE_UNKNOWN,
        APP_STATE_NOT_INSTALLED,
    }
)

PLATFORMS = ["binary_sensor", "sensor", "button"]
