from typing import Optional

from pymongo import MongoClient
from pymongo.database import Database

from core.settings import settings

_mongo_client: Optional[MongoClient] = None


def get_mongo_client() -> MongoClient:
    global _mongo_client
    if _mongo_client is None:
        _mongo_client = MongoClient(settings.mongodb_uri)
    return _mongo_client


def get_database() -> Database:
    return get_mongo_client()[settings.mongodb_db_name]
