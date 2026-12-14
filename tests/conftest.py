import pytest

from app.models import Settings


@pytest.fixture
def settings():
    return Settings(_env_file=None, demo_mode=True, database_url="", session_secret="test-only")
