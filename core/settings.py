from pydantic_settings import BaseSettings
from pydantic import ConfigDict

import json
from typing import Dict, List, Literal
import os


class Settings(BaseSettings):
    app_name: str = "RAG Dashboard"
    app_version: str = "1.0.0"
    debug: bool = True
    environment: str = "development"

    host: str = "0.0.0.0"
    port: int = 8000

    jwt_secret_key: str = ""
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 30
    jwt_refresh_token_expire_days: int = 7
    password_reset_expire_minutes: int = 30

    allowed_origins_str: str = "http://localhost:3000,http://localhost:8000,http://localhost:5173"

    database_url: str = ""

    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: str = ""
    
    mongodb_uri: str = ""
    mongodb_db_name: str = "rag_dashboard"
    mongodb_collection_name: str = "documents"
    mongodb_vector_index_name: str = "vector_index"

    embedding_model: str = "all-MiniLM-L6-v2"
    chunk_size: int = 1000
    chunk_overlap: int = 150
    # Vector search relevance (0.5 ~ unrelated for this model); hits below it are ignored
    retrieval_min_score: float = 0.62

    llm_timeout_seconds: float = 60
    # Flashcard/quiz generation writes much more text than a chat reply
    llm_generation_timeout_seconds: float = 150
    chat_history_limit: int = 10

    # cli: Claude Code logged in on this machine (local testing). api: provider APIs via LiteLLM.
    llm_mode: Literal["cli", "api"] = "cli"
    # LiteLLM model strings per task, e.g. "<provider>/<model>". Required in api mode.
    llm_model_chat: str = ""
    llm_model_flashcards: str = ""
    llm_model_quizzes: str = ""
    llm_model_notebook: str = ""
    llm_model_mail: str = ""
    llm_model_mail_check: str = ""
    # Optional USD prices per million tokens for models LiteLLM can't price:
    # {"<model>": {"input_per_mtok": 1.0, "output_per_mtok": 5.0}}
    llm_price_overrides_json: str = ""

    # Pauses AI for everyone once today's (UTC) spend reaches it
    ai_daily_spend_cap_usd: float = 5.0
    limit_chat_per_day: int = 50
    limit_flashcards_per_day: int = 5
    limit_quizzes_per_day: int = 5
    limit_notebook_per_day: int = 30
    limit_mail_per_day: int = 20
    # AI calls that look for events in new mail; each reads up to 15 mails
    limit_mail_check_per_day: int = 20

    # Gmail connection. Left empty, the Integrations page shows Gmail as not available
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = ""
    # Fernet key that encrypts stored Google tokens. Changing it makes everyone reconnect
    integrations_key: str = ""

    max_file_size_mb: int = 20
    max_documents_per_user: int = 50
    max_uploads_per_day: int = 10
    allowed_file_types_str: str = "pdf,txt,md"

    model_config = ConfigDict(
        env_file=".env",
        case_sensitive=False,
        extra="ignore",
    )

    @property
    def allowed_origins(self) -> List[str]:
        return [origin.strip() for origin in self.allowed_origins_str.split(",") if origin.strip()]

    @property
    def allowed_file_types(self) -> List[str]:
        return [ftype.strip() for ftype in self.allowed_file_types_str.split(",") if ftype.strip()]

    @property
    def llm_price_overrides(self) -> Dict[str, Dict[str, float]]:
        return json.loads(self.llm_price_overrides_json) if self.llm_price_overrides_json.strip() else {}

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024


settings = Settings()