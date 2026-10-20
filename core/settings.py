from pydantic_settings import BaseSettings
from pydantic import ConfigDict

from typing import List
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

    openrouter_api_key: str = ""
    openrouter_model: str = "minimax/minimax-m3.1-flash:free"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_reasoning_enabled: bool = True
    llm_timeout_seconds: float = 60
    # Flashcard/quiz generation writes much more text than a chat reply
    llm_generation_timeout_seconds: float = 150
    chat_history_limit: int = 10

    max_file_size_mb: int = 50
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
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024


settings = Settings()