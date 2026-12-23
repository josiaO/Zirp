"""Keys of outside services live in the SecretStore, never in zirp.env or its backup."""

from __future__ import annotations

import pytest

from app import env_tool
from app.config import Settings, settings
from app.infrastructure import secrets as store_module
from app.services import integration_secrets as keys


@pytest.fixture(autouse=True)
def same_settings_afterwards():
    before = {name: getattr(settings, name) for name in keys.KINDS}
    yield
    for name, value in before.items():
        setattr(settings, name, value)


@pytest.fixture()
def env_file(tmp_path):
    return tmp_path / "zirp.env"


def on_disk(folder) -> str:
    return "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in folder.rglob("*") if p.is_file())


def test_every_secret_setting_is_covered():
    """A new key added to the settings must go to the secret store too."""
    looks_secret = {name for name in Settings.model_fields if env_tool.is_secret(name)} | {"alerts_sms_custom_token"}
    not_a_key_of_an_outside_service = {"bootstrap_password", "kiosk_tls_key", "secrets_backend"}
    assert looks_secret - not_a_key_of_an_outside_service == set(keys.KINDS)


def test_values_move_out_of_the_file_and_its_old_backup(env_file):
    env_file.write_text("# keys\nSMARTPARK_SITE_NAME=Mall\nSMARTPARK_CLICKPESA_API_KEY=live-key-1\n"
                        "#SMARTPARK_CLICKPESA_API_KEY=rotated-key-0\nexport SMARTPARK_ALERTS_SMTP_PASSWORD=\"mail pass\"\n", encoding="utf-8")
    env_file.with_name("zirp.env.bak").write_text("SMARTPARK_CLICKPESA_API_KEY=older-key\nSMARTPARK_SITE_NAME=Before\n", encoding="utf-8")
    assert keys.migrate(env_file) == ["alerts_smtp_password", "clickpesa_api_key"]
    left = on_disk(env_file.parent)
    for secret in ("live-key-1", "rotated-key-0", "mail pass", "older-key"):
        assert secret not in left
    assert "SMARTPARK_SITE_NAME=Mall" in env_file.read_text(encoding="utf-8")
    assert keys.read("clickpesa_api_key") == "live-key-1" and keys.read("alerts_smtp_password") == "mail pass"
    assert keys.migrate(env_file) == []                        # a second start changes nothing
    assert keys.read("clickpesa_api_key") == "live-key-1"


def test_an_old_backup_is_cleaned_when_the_file_has_no_keys(env_file):
    env_file.write_text("SMARTPARK_SITE_NAME=Mall\n", encoding="utf-8")
    env_file.with_name("zirp.env.bak").write_text("SMARTPARK_GEMINI_API_KEY=old-ai-key\n", encoding="utf-8")
    keys.migrate(env_file)
    assert "old-ai-key" not in on_disk(env_file.parent)


def test_an_empty_line_does_not_forget_a_stored_key(env_file):
    keys.save("clickpesa_api_key", "kept")
    env_file.write_text("SMARTPARK_CLICKPESA_API_KEY=\n", encoding="utf-8")
    keys.migrate(env_file)
    assert keys.read("clickpesa_api_key") == "kept"


def test_a_failed_store_leaves_the_working_line_in_place(env_file, monkeypatch):
    class Broken(store_module.MemorySecretStore):
        def put(self, ref, secret):
            raise store_module.SecretStoreError("no")

    store_module.set_secret_store(Broken())
    env_file.write_text("SMARTPARK_CLICKPESA_API_KEY=still-works\n", encoding="utf-8")
    monkeypatch.setenv("SMARTPARK_ENV_FILE", str(env_file))
    keys.start("site-service", move=True)                      # never raises
    assert "still-works" in env_file.read_text(encoding="utf-8")


def test_backup_of_a_normal_change_holds_no_secret(env_file):
    env_file.write_text("SMARTPARK_BOOTSTRAP_PASSWORD=first-login\nSMARTPARK_CLICKPESA_API_KEY=abc-live\n"
                        "SMARTPARK_DATABASE_URL=postgresql://zirp:db-pass@localhost/zirp\nSMARTPARK_SITE_NAME=Old\n", encoding="utf-8")
    env_tool.write_env(env_file, {"SMARTPARK_SITE_NAME": "New"})
    backup = env_file.with_name("zirp.env.bak").read_text(encoding="utf-8")
    assert "Old" in backup
    assert not any(secret in backup for secret in ("first-login", "abc-live", "db-pass"))


def test_stored_values_are_loaded_but_the_process_environment_wins(monkeypatch):
    keys.save("clickpesa_api_key", "from-store")
    keys.save("alerts_webhook_secret", "from-store-too")
    monkeypatch.setenv("SMARTPARK_ALERTS_WEBHOOK_SECRET", "from-env")
    settings.alerts_webhook_secret = "from-env"
    assert keys.load() == ["clickpesa_api_key"]
    assert settings.clickpesa_api_key == "from-store" and settings.alerts_webhook_secret == "from-env"


def test_the_camera_password_choice_db_does_not_put_keys_back_in_plain_text(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "secrets_backend", "db")
    monkeypatch.setattr(type(settings), "data_dir", tmp_path, raising=False)
    store_module.set_secret_store(None)
    assert keys._store().backend in {"dpapi", "file"}


def test_command_line_stores_shows_and_forgets(env_file, monkeypatch, capsys):
    monkeypatch.setenv("SMARTPARK_ENV_FILE", str(env_file))
    assert env_tool.main(["set", "clickpesa_api_key=command-line-key"]) == 0
    assert keys.read("clickpesa_api_key") == "command-line-key"
    assert env_tool.main(["get", "clickpesa_api_key"]) == 0
    out = capsys.readouterr().out
    assert "[secret store]" in out and "command-line-key" not in out
    assert env_tool.main(["unset", "clickpesa_api_key"]) == 0
    assert keys.read("clickpesa_api_key") is None
    assert "command-line-key" not in on_disk(env_file.parent)


def test_another_file_cannot_overwrite_this_computers_keys(env_file, monkeypatch, tmp_path):
    keys.save("clickpesa_api_key", "live")
    monkeypatch.setenv("SMARTPARK_ENV_FILE", str(env_file))
    assert env_tool.main(["--env-file", str(tmp_path / "other.env"), "set", "clickpesa_api_key=x"]) == 2
    assert keys.read("clickpesa_api_key") == "live"


def test_fingerprint_tells_keys_apart_and_shows_neither():
    assert keys.fingerprint("") == ""
    assert len(keys.fingerprint("key-one")) == 4 and keys.fingerprint("key-one") != keys.fingerprint("key-two")
    assert keys.fingerprint("key-one") not in "key-one"
