# Copyright (c) 2026 Efstratios Goudelis

import json
import stat
from argparse import Namespace

import pytest

from common import appconfig, appsettings
from common import arguments as arguments_module
from handlers.entities import appsettings as appsettings_handlers


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        json.dump(payload, file, indent=2)
        file.write("\n")


def _read_json(path):
    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def _build_service(tmp_path):
    service = appsettings.AppSettingsService()
    service.config_path = tmp_path / "app_config.json"
    return service


def test_get_payload_marks_cli_override_and_file_source(tmp_path, monkeypatch):
    service = _build_service(tmp_path)
    _write_json(
        service.config_path,
        {
            "host": "127.0.0.1",
            "port": 5050,
        },
    )

    monkeypatch.setattr(appsettings.arguments, "host", "127.0.0.1", raising=False)
    monkeypatch.setattr(appsettings.arguments, "port", 5050, raising=False)
    monkeypatch.setattr(appsettings, "app_config_cli_overrides", {"host"})

    payload = service.get_payload()

    assert payload["locked"]["host"] is True
    assert payload["source"]["host"] == "cli"
    assert payload["source"]["port"] == "file"
    assert payload["defined_in_file"]["host"] is True
    assert payload["defined_in_file"]["port"] is True


def test_update_rejects_unknown_settings(tmp_path):
    service = _build_service(tmp_path)

    result = service.update({"not_a_setting": 1})

    assert result["success"] is False
    assert "Unknown settings" in result["error"]


def test_legacy_secret_key_is_preserved_without_being_exposed(tmp_path):
    service = _build_service(tmp_path)
    _write_json(service.config_path, {"secret_key": "legacy-value", "log_level": "INFO"})

    assert appconfig.load_app_config(service.config_path)["secret_key"] == "legacy-value"
    payload = service.get_payload()
    assert "secret_key" not in payload["values"]
    assert "secret_key" not in {field["key"] for field in payload["fields"]}

    result = service.update({"log_level": "DEBUG"})
    assert result["success"] is True
    assert _read_json(service.config_path)["secret_key"] == "legacy-value"
    assert service.update({"secret_key": "replacement"})["success"] is False


def test_new_configs_omit_secret_key_but_legacy_cli_flag_is_accepted(tmp_path):
    config_path = tmp_path / "new_app_config.json"

    appconfig.load_app_config(config_path)

    assert "secret_key" not in _read_json(config_path)
    assert (
        arguments_module.parser.parse_args(["--secret-key", "legacy-value"]).secret_key
        == "legacy-value"
    )
    assert not hasattr(arguments_module.arguments, "secret_key")


def test_update_returns_validation_errors(tmp_path):
    service = _build_service(tmp_path)

    result = service.update({"port": 99999})

    assert result["success"] is False
    assert result["error"] == "One or more settings are invalid"
    assert "port" in result["data"]["validation_errors"]


def test_update_rejects_cli_controlled_port_without_writing_config(tmp_path, monkeypatch):
    service = _build_service(tmp_path)
    _write_json(service.config_path, {"port": 5000})
    monkeypatch.setattr(appsettings, "app_config_cli_overrides", {"port"})

    result = service.update({"port": 8080})

    assert result["success"] is False
    assert "startup command" in result["data"]["validation_errors"]["port"]
    assert _read_json(service.config_path)["port"] == 5000


def test_update_hot_apply_updates_runtime_and_removes_legacy_alias(tmp_path, monkeypatch):
    service = _build_service(tmp_path)
    _write_json(
        service.config_path,
        {
            "tle_sync_transmitter_urls": ["https://legacy.example.com/transmitters.json"],
        },
    )
    monkeypatch.setattr(
        appsettings.arguments,
        "orbital_sync_transmitter_urls",
        ["https://legacy.example.com/transmitters.json"],
        raising=False,
    )
    monkeypatch.setattr(
        appsettings.arguments,
        "tle_sync_transmitter_urls",
        ["https://legacy.example.com/transmitters.json"],
        raising=False,
    )

    result = service.update(
        {"orbital_sync_transmitter_urls": ["https://new.example.com/transmitters.json"]}
    )

    assert result["success"] is True
    data = result["data"]
    assert data["changed_hot_keys"] == ["orbital_sync_transmitter_urls"]
    assert data["changed_restart_keys"] == []
    assert data["restart_required"] is False
    assert appsettings.arguments.orbital_sync_transmitter_urls == [
        "https://new.example.com/transmitters.json"
    ]
    assert appsettings.arguments.tle_sync_transmitter_urls == [
        "https://new.example.com/transmitters.json"
    ]

    written = _read_json(service.config_path)
    assert written["orbital_sync_transmitter_urls"] == ["https://new.example.com/transmitters.json"]
    assert "tle_sync_transmitter_urls" not in written


def test_update_restart_required_setting_persists_but_does_not_hot_apply(tmp_path, monkeypatch):
    service = _build_service(tmp_path)
    _write_json(
        service.config_path,
        {
            "host": "0.0.0.0",
        },
    )
    monkeypatch.setattr(appsettings.arguments, "host", "0.0.0.0", raising=False)

    result = service.update({"host": "127.0.0.1"})

    assert result["success"] is True
    data = result["data"]
    assert data["changed_keys"] == ["host"]
    assert data["changed_hot_keys"] == []
    assert data["changed_restart_keys"] == ["host"]
    assert data["restart_required"] is True
    # restart_required settings should not mutate runtime arguments until restart.
    assert appsettings.arguments.host == "0.0.0.0"

    written = _read_json(service.config_path)
    assert written["host"] == "127.0.0.1"


def test_parakeet_url_hot_applies_and_rejects_invalid_urls(tmp_path, monkeypatch):
    service = _build_service(tmp_path)
    assert appsettings.DEFAULT_APP_CONFIG["parakeet_url"] == ""
    monkeypatch.setattr(
        appsettings.arguments,
        "parakeet_url",
        appsettings.DEFAULT_APP_CONFIG["parakeet_url"],
        raising=False,
    )

    for invalid_url in ("file:///etc/passwd", "http://user@host", "http://host:bad"):
        invalid = service.update({"parakeet_url": invalid_url})
        assert invalid["success"] is False
        assert "parakeet_url" in invalid["data"]["validation_errors"]

    result = service.update({"parakeet_url": "https://new.example.test/parakeet"})
    assert result["success"] is True
    assert result["data"]["changed_hot_keys"] == ["parakeet_url"]
    assert result["data"]["restart_required"] is False
    assert appsettings.arguments.parakeet_url == "https://new.example.test/parakeet"
    assert _read_json(service.config_path)["parakeet_url"] == "https://new.example.test/parakeet"

    cleared = service.update({"parakeet_url": ""})
    assert cleared["success"] is True
    assert cleared["data"]["changed_hot_keys"] == ["parakeet_url"]
    assert appsettings.arguments.parakeet_url == ""
    assert _read_json(service.config_path)["parakeet_url"] == ""


def test_libretranslate_url_is_empty_by_default_and_hot_applied(tmp_path, monkeypatch):
    service = _build_service(tmp_path)
    assert appsettings.DEFAULT_APP_CONFIG["libretranslate_url"] == ""
    monkeypatch.setattr(appsettings.arguments, "libretranslate_url", "", raising=False)

    invalid = service.update({"libretranslate_url": "http://user@localhost"})
    assert invalid["success"] is False
    assert "libretranslate_url" in invalid["data"]["validation_errors"]

    updated = service.update({"libretranslate_url": "https://translate.example.org/"})
    assert updated["success"] is True
    assert updated["data"]["changed_hot_keys"] == ["libretranslate_url"]
    assert appsettings.arguments.libretranslate_url == "https://translate.example.org/"

    cleared = service.update({"libretranslate_url": ""})
    assert cleared["success"] is True
    assert appsettings.arguments.libretranslate_url == ""


@pytest.mark.parametrize("key", ["runonce_soapy_discovery", "enable_soapy_discovery"])
def test_startup_discovery_options_are_removed(tmp_path, key):
    config_path = tmp_path / "app_config.json"
    fresh = appconfig.load_app_config(config_path)
    assert key not in fresh
    assert key not in _read_json(config_path)
    assert "_manual_soapy_discovery_migrated" not in _read_json(config_path)

    with pytest.raises(SystemExit) as exc:
        arguments_module.parser.parse_args([f"--{key.replace('_', '-')}", "true"])
    assert exc.value.code == 2
    assert not hasattr(arguments_module.arguments, key)

    # Existing config files can retain obsolete keys without exposing controls.
    legacy = {key: True, "port": 5050, "secret_key": "keep"}
    _write_json(config_path, legacy)
    assert appconfig.load_app_config(config_path)["port"] == 5050
    assert _read_json(config_path) == legacy
    service = _build_service(tmp_path)
    payload = service.get_payload()
    assert key not in payload["values"]
    assert key not in {field["key"] for field in payload["fields"]}
    assert service.update({key: True})["success"] is False


@pytest.mark.parametrize(
    "key",
    [
        "orbital_sync_satellite_metadata_urls",
        "orbital_sync_transmitter_urls",
        "tle_sync_satellite_metadata_urls",
        "tle_sync_transmitter_urls",
    ],
)
def test_default_sync_urls_use_https(key):
    # Metadata fetched in clear text can be altered in transit.
    for defaults in (appconfig.DEFAULT_APP_CONFIG, vars(arguments_module.arguments)):
        assert defaults[key]
        assert all(url.startswith("https://") for url in defaults[key])


# --- Sign-in provider settings ------------------------------------------------------------

OIDC_SECRET_VALUE = "provider-client-secret-value"


@pytest.fixture
def oidc_runtime(monkeypatch):
    """Restore the hot-applied provider settings after each test."""
    for key in appconfig.OIDC_CONFIG_KEYS:
        monkeypatch.setattr(
            appsettings.arguments, key, appconfig.DEFAULT_APP_CONFIG[key], raising=False
        )
    monkeypatch.setattr(appsettings, "app_config_cli_overrides", set())


def _enable_values(**overrides):
    values = {
        "oidc_enabled": True,
        "oidc_issuer_url": "https://idp.example/application/o/gs/",
        "oidc_client_id": "ground-station",
        "oidc_client_secret": OIDC_SECRET_VALUE,
        "oidc_operator_group": "gs-operators",
    }
    values.update(overrides)
    return values


def test_startup_log_text_leaves_secrets_out():
    text = appsettings.describe_arguments(
        Namespace(port=7000, oidc_client_secret=OIDC_SECRET_VALUE, secret_key="legacy-value")
    )

    assert OIDC_SECRET_VALUE not in text
    assert "legacy-value" not in text
    assert "port=7000" in text
    assert "oidc_client_secret='***'" in text
    assert "oidc_client_secret=''" in appsettings.describe_arguments(
        Namespace(oidc_client_secret="")
    )


def test_client_secret_is_never_returned(tmp_path, oidc_runtime):
    service = _build_service(tmp_path)
    result = service.update(_enable_values())
    assert result["success"] is True
    assert OIDC_SECRET_VALUE not in json.dumps(result)

    payload = service.get_payload()
    assert payload["values"]["oidc_client_secret"] == ""
    assert payload["secret_set"]["oidc_client_secret"] is True
    assert OIDC_SECRET_VALUE not in json.dumps(payload)
    # It is stored and applied, just never sent back.
    assert _read_json(service.config_path)["oidc_client_secret"] == OIDC_SECRET_VALUE
    assert appsettings.arguments.oidc_client_secret == OIDC_SECRET_VALUE


def test_empty_secret_keeps_the_stored_one(tmp_path, oidc_runtime):
    service = _build_service(tmp_path)
    service.update(_enable_values())
    result = service.update({"oidc_client_secret": "", "oidc_admin_group": "gs-admins"})
    assert result["success"] is True
    assert _read_json(service.config_path)["oidc_client_secret"] == OIDC_SECRET_VALUE


def test_secret_is_cleared_only_explicitly(tmp_path, oidc_runtime):
    service = _build_service(tmp_path)
    service.update(_enable_values())
    result = service.update({}, clear_secrets=["oidc_client_secret"])
    assert result["success"] is True
    assert _read_json(service.config_path)["oidc_client_secret"] == ""
    assert service.get_payload()["secret_set"]["oidc_client_secret"] is False
    # Only sensitive fields can be cleared this way.
    assert service.update({}, clear_secrets=["oidc_client_id"])["success"] is False


@pytest.mark.parametrize(
    ("values", "field"),
    [
        (_enable_values(oidc_issuer_url=""), "oidc_issuer_url"),
        (_enable_values(oidc_client_id=""), "oidc_client_id"),
        (_enable_values(oidc_operator_group=""), "oidc_admin_group"),
        (_enable_values(oidc_issuer_url="http://idp.example/"), "oidc_issuer_url"),
        (_enable_values(oidc_issuer_url="https://u:p@idp.example/"), "oidc_issuer_url"),
        (_enable_values(oidc_redirect_base_url="https://gs.example/app"), "oidc_redirect_base_url"),
    ],
)
def test_provider_settings_are_validated(tmp_path, oidc_runtime, values, field):
    service = _build_service(tmp_path)
    result = service.update(values)
    assert result["success"] is False
    assert field in result["data"]["validation_errors"]
    assert not service.config_path.exists()


def test_localhost_http_issuer_is_allowed(tmp_path, oidc_runtime):
    service = _build_service(tmp_path)
    result = service.update(_enable_values(oidc_issuer_url="http://localhost:9000/o/gs/"))
    assert result["success"] is True


def test_provider_settings_can_be_saved_while_off(tmp_path, oidc_runtime):
    service = _build_service(tmp_path)
    assert service.update({"oidc_client_id": "ground-station"})["success"] is True


def test_changing_provider_settings_resets_oidc_caches(tmp_path, oidc_runtime, monkeypatch):
    service = _build_service(tmp_path)
    calls = []
    monkeypatch.setattr(appsettings.oidc, "reset_caches", lambda: calls.append(True))
    service.update({"log_level": "DEBUG"})
    assert calls == []
    service.update(_enable_values())
    assert calls == [True]


async def test_update_handler_logs_keys_but_never_values(tmp_path, oidc_runtime, monkeypatch):
    service = _build_service(tmp_path)
    monkeypatch.setattr(appsettings_handlers, "app_settings_service", service)

    class RecordingLogger:
        def __init__(self):
            self.lines = []

        def debug(self, message, *args):
            self.lines.append(message % args if args else message)

    logger = RecordingLogger()
    reply = await appsettings_handlers.update_app_config(
        None, {"values": _enable_values()}, logger, "sid"
    )
    assert reply["success"] is True
    assert OIDC_SECRET_VALUE not in json.dumps(reply)
    assert logger.lines and all(OIDC_SECRET_VALUE not in line for line in logger.lines)

    cleared = await appsettings_handlers.update_app_config(
        None, {"values": {}, "clear_secrets": ["oidc_client_secret"]}, logger, "sid"
    )
    assert cleared["success"] is True
    assert service.get_payload()["secret_set"]["oidc_client_secret"] is False


async def test_connection_test_handler_reports_the_provider_or_the_reason(monkeypatch):
    class Logger:
        def info(self, *args):
            pass

    asked = []

    async def _usable(issuer):
        asked.append(issuer)
        return {"issuer": issuer, "algorithms": ["RS256"]}

    monkeypatch.setattr(appsettings_handlers.oidc, "check_provider", _usable)
    # The address is taken from the request, so it can be tested before it is saved.
    reply = await appsettings_handlers.check_oidc_connection(
        None, {"issuer_url": " https://idp.example/ "}, Logger(), "sid"
    )
    assert reply == {
        "success": True,
        "data": {"issuer": "https://idp.example/", "algorithms": ["RS256"]},
    }
    assert asked == ["https://idp.example/"]

    async def _refused(issuer):
        raise appsettings_handlers.oidc.OidcError("provider_error", "discovery_issuer_mismatch")

    monkeypatch.setattr(appsettings_handlers.oidc, "check_provider", _refused)
    reply = await appsettings_handlers.check_oidc_connection(None, None, Logger(), "sid")
    assert reply == {"success": False, "error": "discovery_issuer_mismatch"}


def _mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_saving_makes_the_config_file_private(tmp_path):
    # The file can hold the provider's client secret. Start from the state an older version
    # left behind: a readable config, and a readable temporary file from an interrupted save.
    service = _build_service(tmp_path)
    _write_json(service.config_path, {"port": 5050})
    service.config_path.chmod(0o644)
    leftover = tmp_path / ".app_config.json.tmp"
    leftover.write_text("{}", encoding="utf-8")
    leftover.chmod(0o644)

    appsettings._atomic_write_json(service.config_path, {"port": 5051})

    assert _read_json(service.config_path) == {"port": 5051}
    assert _mode(service.config_path) == 0o600
    assert not leftover.exists()


def test_default_config_file_is_created_private(tmp_path):
    config_path = tmp_path / "configs" / "app_config.json"
    assert appconfig.load_app_config(config_path) == appconfig.DEFAULT_APP_CONFIG
    assert _read_json(config_path) == appconfig.DEFAULT_APP_CONFIG
    assert _mode(config_path) == 0o600
