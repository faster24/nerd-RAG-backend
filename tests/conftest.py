import os

# Settings are read at import time, so the secret must be set before the app is imported
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-that-is-long-enough-for-hs256")
