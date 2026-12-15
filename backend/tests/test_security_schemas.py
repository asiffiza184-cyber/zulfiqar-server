from app.security import SecurityStore
import pytest


def test_username_validation():
    assert SecurityStore.normalize_username("  Owner_01 ") == "owner_01"
    with pytest.raises(ValueError):
        SecurityStore.normalize_username("x")
    with pytest.raises(ValueError):
        SecurityStore.normalize_username("bad name")
