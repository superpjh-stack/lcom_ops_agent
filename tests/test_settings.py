import pytest

from lcompro import settings

GOOD = {"LCOMPRO_TARGET_URL": "https://h.example:8441/guide/usecases",
        "LCOMPRO_ADMIN_PASSWORD": "p" * 12, "LCOMPRO_SESSION_SECRET": "s" * 32}


def test_load_reduces_the_target_to_its_base():
    cfg = settings.load(GOOD)
    assert (cfg.target_base, cfg.admin_user, cfg.env, cfg.watch) == ("https://h.example:8441", "operator", "dev", True)
    assert str(cfg.db_path) == "data/lcompro.db"


def test_missing_and_weak_values_are_all_named_without_values():
    with pytest.raises(settings.SettingsError) as e:
        settings.load({"LCOMPRO_ADMIN_PASSWORD": "short-pw", "LCOMPRO_TARGET_URL": "h.example"})
    msg = str(e.value)
    assert all(n in msg for n in ("LCOMPRO_TARGET_URL", "LCOMPRO_ADMIN_PASSWORD", "LCOMPRO_SESSION_SECRET"))
    assert "short-pw" not in msg and "h.example" not in msg


def test_watch_can_be_turned_off():
    assert settings.load({**GOOD, "LCOMPRO_WATCH": "0"}).watch is False


def test_env_must_be_dev_or_prod():
    assert settings.load({**GOOD, "LCOMPRO_ENV": "prod"}).env == "prod"
    with pytest.raises(settings.SettingsError) as e:
        settings.load({**GOOD, "LCOMPRO_ENV": "staging"})
    assert "LCOMPRO_ENV" in str(e.value)
