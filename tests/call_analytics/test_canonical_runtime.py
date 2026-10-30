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
