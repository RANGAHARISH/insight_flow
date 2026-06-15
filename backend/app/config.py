"""Application configuration loaded from environment variables."""

import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env from backend directory
env_path = Path(__file__).parent.parent / ".env"
load_dotenv(env_path)


class Settings:
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    # Database: supports SQLite (local) and PostgreSQL (Vercel/Render/Neon)
    # For Vercel: set DATABASE_URL or it will use POSTGRES_URL from Vercel Postgres
    DATABASE_URL: str = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or "sqlite:///./insightflow.db"
    SECRET_KEY: str = os.getenv("SECRET_KEY", "default-dev-key")
    DEBUG: bool = os.getenv("DEBUG", "False").lower() == "true"

    # Gemini model (gemini-2.5-flash-lite: 1500 req/day free, fast)
    LLM_MODEL: str = "gemini-2.5-flash-lite"
    EMBEDDING_MODEL: str = "gemini-2.5-flash-lite"

    # File storage
    UPLOAD_DIR: str = os.getenv("UPLOAD_DIR", str(Path(__file__).parent.parent / "uploads"))
    MAX_UPLOAD_SIZE: int = 10 * 1024 * 1024  # 10MB

    # CORS
    CORS_ORIGINS: list = ["http://localhost:3000", "http://localhost:3001"]


settings = Settings()

# Create upload directory
os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
