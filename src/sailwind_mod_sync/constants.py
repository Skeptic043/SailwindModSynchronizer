STEAM_APP_ID = "1764530"
GAME_EXE_NAME = "Sailwind.exe"
DEFAULT_GAME_PATH = r"D:\SteamLibrary\steamapps\common\Sailwind"

APP_NAME = "Sailwind Mod Synchronizer"
APP_VERSION = "0.11.1rc11"
APP_REPO = "https://github.com/foxyv/SailwindModSynchronizer"
# Help for people whose system can't open .rar mods (no bsdtar).
RAR_HELP_URL = f"{APP_REPO}/blob/master/docs/rar.md"
APP_OWNER = "foxyv"
APP_REPO_NAME = "SailwindModSynchronizer"
APP_CATALOG_BRANCH = "master"
APP_CATALOG_MODLIST_PATH = "catalog/ModList.json"
APP_CATALOG_VERSIONS_PATH = "catalog/release_versions.json"
APP_RELEASE_INDEX_PATH = "release-index.json"
# With a GitHub token, repositories the index checked longer ago than this are looked up on GitHub instead.
RELEASE_INDEX_MAX_AGE_SECONDS = 3 * 60 * 60
# Without a token the index is the main source, and GitHub often starts its scheduled rebuilds many hours late.
TOKENLESS_INDEX_MAX_AGE_SECONDS = 24 * 60 * 60
TOKENLESS_FALLBACK_MAX_REPOS = 10
GITHUB_NEW_TOKEN_URL = (
    "https://github.com/settings/tokens/new?description=Sailwind+Mod+Synchronizer"
)
USER_AGENT = f"SailwindModSynchronizer/{APP_VERSION}"
UPDATE_CHECK_HOURS = 24
CATALOG_REFRESH_HOURS = 24

DEFAULT_BEPINEX_VERSION = "5.4.2305"
BEPINEX_NAMESPACE = "BepInEx"
BEPINEX_PACK_NAME = "BepInExPack"

MVC_OWNER = "bryon82"
MVC_REPO = "SailwindModVersionChecker"
MVC_BRANCH = "main"

JSDELIVR_MODLIST = (
    f"https://cdn.jsdelivr.net/gh/{MVC_OWNER}/{MVC_REPO}@{MVC_BRANCH}/ModList.json"
)
JSDELIVR_VERSIONS = (
    f"https://cdn.jsdelivr.net/gh/{MVC_OWNER}/{MVC_REPO}@{MVC_BRANCH}/release_versions.json"
)
GITHUB_RAW_MODLIST = (
    f"https://raw.githubusercontent.com/{MVC_OWNER}/{MVC_REPO}/{MVC_BRANCH}/ModList.json"
)
GITHUB_RAW_VERSIONS = (
    f"https://raw.githubusercontent.com/{MVC_OWNER}/{MVC_REPO}/{MVC_BRANCH}/release_versions.json"
)

JSDELIVR_APP_MODLIST = (
    f"https://cdn.jsdelivr.net/gh/{APP_OWNER}/{APP_REPO_NAME}@{APP_CATALOG_BRANCH}/{APP_CATALOG_MODLIST_PATH}"
)
JSDELIVR_APP_VERSIONS = (
    f"https://cdn.jsdelivr.net/gh/{APP_OWNER}/{APP_REPO_NAME}@{APP_CATALOG_BRANCH}/{APP_CATALOG_VERSIONS_PATH}"
)
GITHUB_RAW_APP_MODLIST = (
    f"https://raw.githubusercontent.com/{APP_OWNER}/{APP_REPO_NAME}/{APP_CATALOG_BRANCH}/{APP_CATALOG_MODLIST_PATH}"
)
GITHUB_RAW_APP_VERSIONS = (
    f"https://raw.githubusercontent.com/{APP_OWNER}/{APP_REPO_NAME}/{APP_CATALOG_BRANCH}/{APP_CATALOG_VERSIONS_PATH}"
)
# Published by .github/workflows/release-index.yml with GitHub Pages.
RELEASE_INDEX_URL = f"https://{APP_OWNER.lower()}.github.io/{APP_REPO_NAME}/{APP_RELEASE_INDEX_PATH}"

THUNDERSTORE_PACK_API = (
    f"https://thunderstore.io/api/experimental/package/{BEPINEX_NAMESPACE}/{BEPINEX_PACK_NAME}/"
)
THUNDERSTORE_DOWNLOAD = (
    "https://thunderstore.io/package/download/{namespace}/{name}/{version}/"
)

CONFIG_FILENAME = "config.json"
DEFAULT_PACK_NAME = "Default"
# A profile's folder for plugin folders that were in the way of an install and that no mod owned.
REPLACED_FOLDERS_DIR = "replaced-folders"
