from pathlib import Path

import yaml


def test_production_runtime_publishes_only_https() -> None:
    config = yaml.safe_load(Path("compose.yaml").read_text())
    publications = [
        (name, port["target"], str(port["published"]))
        for name, service in config["services"].items()
        for port in service.get("ports", [])
    ]

    assert publications == [("proxy", 443, "443")]


def test_broker_recreation_reuses_its_existing_volume_and_node_identity() -> None:
    config = yaml.safe_load(Path("compose.yaml").read_text())
    broker = config["services"]["rabbitmq"]
    volume = config["volumes"][broker["volumes"][0]["source"]]

    assert volume["external"] is True
    assert "VOICE_RABBITMQ_DATA_VOLUME:?" in volume["name"]
    assert "VOICE_RABBITMQ_HOSTNAME:?" in broker["hostname"]
    assert broker["volumes"][0]["target"] == "/var/lib/rabbitmq"


def test_single_inkling_runtime_on_gpu_for_all_reports() -> None:
    from call_analytics.bootstrap import AppSettings

    services = yaml.safe_load(Path("compose.yaml").read_text())["services"]
    assert "qwen-api" not in services
    server = services["inkling-api"]
    assert server["entrypoint"] == "/runtime/llama-server"
    command = server["command"]
    assert command[command.index("-c") + 1] == "${VOICE_INKLING_KV_POOL_TOKENS:-294912}"
    assert command[command.index("-ngl") + 1] == "999"
    assert command[command.index("-np") + 1] == "${VOICE_INKLING_SLOTS:-6}"
    assert "--kv-unified" in command
    assert (
        command[command.index("--kv-unified-per-slot") + 1]
        == "${VOICE_INKLING_SLOT_CONTEXT_TOKENS:-81920}"
    )
    assert "--no-context-shift" in command
    assert "--cache-prompt" in command
    assert "--cache-idle-slots" in command
    assert server["deploy"]["resources"]["reservations"]["devices"][0]["device_ids"] == ["0"]
    assert services["worker"]["depends_on"]["inkling-api"]["condition"] == "service_healthy"
    assert (
        services["worker"]["environment"]["VOICE_INKLING_BASE_URL"] == "http://inkling-api:8080/v1"
    )
    settings = AppSettings()
    assert settings.inkling_model == "inkling"
    assert settings.inkling_report_timeout_seconds == 900
    assert settings.inkling_report_max_tokens == 16384
    assert settings.inkling_slots == 6
    assert settings.inkling_kv_pool_tokens == 294912
    assert settings.inkling_slot_context_tokens == 81920
    assert settings.worker_processing_timeout_seconds == 2700.0
    assert settings.worker_report_batch_size == 6
    worker_env = services["worker"]["environment"]
    assert worker_env["VOICE_INKLING_REPORT_TIMEOUT_SECONDS"] == (
        "${VOICE_INKLING_REPORT_TIMEOUT_SECONDS:-900}"
    )
    assert worker_env["VOICE_WORKER_PROCESSING_TIMEOUT_SECONDS"] == (
        "${VOICE_WORKER_PROCESSING_TIMEOUT_SECONDS:-2700}"
    )
    assert worker_env["VOICE_WORKER_STALE_AFTER_SECONDS"] == (
        "${VOICE_WORKER_STALE_AFTER_SECONDS:-3000}"
    )
    broker_args = services["rabbitmq"]["environment"]["RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS"]
    assert "consumer_timeout 7200000" in broker_args
