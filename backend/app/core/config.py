from pathlib import Path
import os


class Settings:
    app_name = "NextPath API"
    api_prefix = "/api/v1"
    data_dir = Path(os.getenv("NEXTPATH_DATA_DIR", str(Path(__file__).resolve().parents[2] / "var")))
    database_url = os.getenv(
        "DATABASE_URL",
        f"sqlite+aiosqlite:///{data_dir / 'nextpath.db'}",
    )
    upload_dir = Path(os.getenv("UPLOAD_DIR", data_dir / "uploads"))
    max_upload_size = 10 * 1024 * 1024
    allowed_origins = os.getenv("ALLOWED_ORIGINS", "").split(",")
    data_admin_key = os.getenv("DATA_ADMIN_KEY")
    public_api_base_url = os.getenv("PUBLIC_API_BASE_URL", "https://nextpath.top/api/v1").rstrip("/")
    wechat_app_id = os.getenv("WECHAT_APP_ID")
    wechat_app_secret = os.getenv("WECHAT_APP_SECRET")
    auth_signing_secret = os.getenv("AUTH_SIGNING_SECRET")
    report_signing_secret = os.getenv("REPORT_SIGNING_SECRET")
    auth_token_ttl_seconds = int(os.getenv("AUTH_TOKEN_TTL_SECONDS", str(30 * 24 * 60 * 60)))
    report_token_ttl_seconds = int(os.getenv("REPORT_TOKEN_TTL_SECONDS", "600"))
    allow_demo_identity = os.getenv("ALLOW_DEMO_IDENTITY", "true").lower() in {"1", "true", "yes"}
    aliyun_ocr_access_key_id = os.getenv("ALIYUN_OCR_ACCESS_KEY_ID")
    aliyun_ocr_access_key_secret = os.getenv("ALIYUN_OCR_ACCESS_KEY_SECRET")
    aliyun_ocr_endpoint = os.getenv("ALIYUN_OCR_ENDPOINT", "ocr-api.cn-hangzhou.aliyuncs.com")
    aliyun_ocr_instance_id = os.getenv("ALIYUN_OCR_INSTANCE_ID")
    ocr_price_per_image = float(os.environ['OCR_PRICE_PER_IMAGE']) if os.getenv('OCR_PRICE_PER_IMAGE') else None
    ocr_price_version = os.getenv('OCR_PRICE_VERSION', 'unconfigured')
    dashscope_api_key = os.getenv("DASHSCOPE_API_KEY")
    ocr_daily_call_limit = int(os.getenv('OCR_DAILY_CALL_LIMIT', '200'))
    analysis_max_attempts = int(os.getenv("ANALYSIS_MAX_ATTEMPTS", "3"))
    analysis_running_timeout_minutes = int(os.getenv("ANALYSIS_RUNNING_TIMEOUT_MINUTES", "5"))
    public_search_provider = os.getenv("PUBLIC_SEARCH_PROVIDER", "disabled").strip().lower()
    public_search_api_key = os.getenv("PUBLIC_SEARCH_API_KEY")
    public_search_timeout_seconds = int(os.getenv("PUBLIC_SEARCH_TIMEOUT_SECONDS", "20"))
    public_search_max_schools_per_run = int(os.getenv("PUBLIC_SEARCH_MAX_SCHOOLS_PER_RUN", "10"))
    public_search_max_results_per_school = int(os.getenv("PUBLIC_SEARCH_MAX_RESULTS_PER_SCHOOL", "5"))
    public_search_extract_mode = os.getenv("PUBLIC_SEARCH_EXTRACT_MODE", "rule").strip().lower()


settings = Settings()
