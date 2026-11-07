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


def test_long_call_budget_and_fp8_cache_survive_container_recreation() -> None:
    config = yaml.safe_load(Path("compose.yaml").read_text())
    qwen = config["services"]["qwen-api"]
    command = qwen["command"]

    assert command[command.index("--max-model-len") + 1].endswith(":-131072}")
    assert command[command.index("--kv-cache-dtype") + 1] == "fp8"
    assert "--calculate-kv-scales" in command
    assert qwen["deploy"]["resources"]["reservations"]["devices"][0]["device_ids"] == ["0"]
    for service in ["worker", "web"]:
        output = config["services"][service]["environment"]["VOICE_QWEN_REPORT_MAX_TOKENS"]
        assert output.endswith(":-16384}")


def test_qwen_runtime_uses_current_fp8_model_and_served_alias() -> None:
    from call_analytics.bootstrap import AppSettings

    config = yaml.safe_load(Path("compose.yaml").read_text())
    command = config["services"]["qwen-api"]["command"]
    assert command[0] == "/models/qwen3.8-27b-fp8"
    assert command[command.index("--served-model-name") + 1] == "${VOICE_QWEN_MODEL:-qwen3.8-27b}"
    assert AppSettings().qwen_model == "qwen3.8-27b"
    assert AppSettings().qwen_report_max_tokens == 16384
    development = yaml.safe_load(Path("docker-compose.voice.yml").read_text())
    local = development["services"]["qwen-api"]["command"]
    assert local[local.index("--model") + 1] == "${VOICE_QWEN_MODEL_ID:-Qwen/Qwen3.8-27B-FP8}"
    assert local[local.index("--served-model-name") + 1] == "${VOICE_QWEN_MODEL:-qwen3.8-27b}"
    assert local[local.index("--kv-cache-dtype") + 1] == "fp8"
