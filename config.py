import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


class Config:
    SECRET_KEY = os.environ.get(
        "SECRET_KEY", "garm-auto-sewa-stem-exhibition-2025-secret"
    )
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        "DATABASE_URL",
        f"sqlite:///{BASE_DIR / 'instance' / 'garm_auto_sewa.db'}",
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    MAX_CONTENT_LENGTH = 4 * 1024 * 1024
    ALLOWED_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp", "svg"}
    UPLOAD_FOLDER = str(BASE_DIR / "static" / "images")
    GOOGLE_MAPS_API_KEY = (
        os.environ.get("VITE_GOOGLE_MAPS_API_KEY")
        or os.environ.get("GOOGLE_MAPS_API_KEY")
        or ""
    )

