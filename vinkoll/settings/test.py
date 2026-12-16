import os

from .development import *  # noqa: F403

# A fixed version, so the suite does not depend on the tag of the checked-out tree.
os.environ["VINKOLL_VERSION"] = "0.0.0-test"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
WHITENOISE_AUTOREFRESH = True
# A real file is required for separate-thread SQLite concurrency tests.
DATABASES["default"]["TEST"] = {  # noqa: F405
    "NAME": os.environ.get("VINKOLL_TEST_DB", str(DATA_DIR / "test.sqlite3")),  # noqa: F405
}
