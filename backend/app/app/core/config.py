import json
from typing import List, Union

from pydantic import AnyHttpUrl, field_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    DEBUG: bool = False
    ENABLE_DOCS: bool = True

    API_V1_STR: str = "/api/v1"
    API_V2_STR: str = "/api/v2"
    SERVER_NAME: str
    SERVER_HOST: AnyHttpUrl
    # BACKEND_CORS_ORIGINS is a JSON-formatted list of origins
    # e.g: '["http://localhost", "http://localhost:4200", "http://localhost:3000", \
    # "http://localhost:8080"]'
    BACKEND_CORS_ORIGINS: List[AnyHttpUrl] = []

    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: Union[str, List[str]]):
        if isinstance(v, str) and not v.startswith("["):
            return [i.strip() for i in v.split(",")]
        elif isinstance(v, (list, str)):
            return v
        raise ValueError(v)

    PROJECT_NAME: str
    SQLALCHEMY_DATABASE_URI: str

    REDIS_HOST: str
    REDIS_PASSWORD: str

    ROLLBAR_ENABLED: bool = True
    ROLLBAR_ENV: str
    ROLLBAR_KEY: str

    NUMBER_POOL_ENABLED: bool = False
    NUMBER_POOL_KEY: str

    ALLOW_BOTS: bool = False

    SESSION_SOURCE_PARAM: Union[str, None] = None
    USER_CONTEXT_ZIP_KEY: Union[str, None] = None
    POOL_CONTEXT_ZIP_KEY: Union[str, None] = None
    TRESTLE_API_KEY: Union[str, None] = None
    USER_CONTEXT_TRESTLE_ZIP_KEY: Union[str, None] = None

    CRITERIA_AREA_CODES_PATH: Union[str, None] = None
    LOC_PHYSICAL_URL_PARAM: Union[str, None] = None
    LOC_INTEREST_URL_PARAM: Union[str, None] = None
    BING_SOURCE_IDS: Union[List[str], None] = None

    MAXMIND_GEOIP_ACCOUNT_ID: Union[int, None] = None
    MAXMIND_GEOIP_LICENSE_KEY: Union[str, None] = None
    MAXMIND_GEOIP_DB_PATH: Union[str, None] = None

    @field_validator("BING_SOURCE_IDS", mode="before")
    @classmethod
    def assemble_bing_source_ids(cls, v: Union[str, int, List[str], None]):
        if v is None:
            return None
        if isinstance(v, list):
            items = [str(i).strip() for i in v if str(i).strip()]
            return items or None
        if isinstance(v, str):
            raw = v.strip()
            if not raw:
                return None
            if raw.startswith("["):
                parsed = json.loads(raw)
                if not isinstance(parsed, list):
                    raise ValueError(v)
                items = [str(i).strip() for i in parsed if str(i).strip()]
                return items or None
            items = [i.strip() for i in raw.split(",") if i.strip()]
            return items or None
        if isinstance(v, int) and not isinstance(v, bool):
            return [str(v)]
        raise ValueError(v)

    model_config = {"case_sensitive": True}


settings = Settings()
