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
    assert command[command.index("-c") + 1] == "81920"
    assert command[command.index("-ngl") + 1] == "999"
    assert server["deploy"]["resources"]["reservations"]["devices"][0]["device_ids"] == ["0"]
    assert services["worker"]["depends_on"]["inkling-api"]["condition"] == "service_healthy"
    assert (
        services["worker"]["environment"]["VOICE_INKLING_BASE_URL"] == "http://inkling-api:8080/v1"
    )
    assert AppSettings().inkling_model == "inkling"
    assert AppSettings().inkling_report_max_tokens == 16384
