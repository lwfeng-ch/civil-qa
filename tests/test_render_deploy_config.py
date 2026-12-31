"""Render 部署件的离线契约测试。

这些测试只读仓库配置，不读取 .env，也不访问网络、Render 或 GitHub。
"""

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
RENDER = ROOT / "deploy" / "render.yaml"
DOCKERFILE = ROOT / "deploy" / "Dockerfile"
ENTRYPOINT = ROOT / "deploy" / "docker-entrypoint.sh"
DEPLOY_SCRIPT = ROOT / "deploy" / "render_deploy.sh"
DOCKERIGNORE = ROOT / ".dockerignore"


def _service() -> dict:
    data = yaml.safe_load(RENDER.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    services = data.get("services")
    assert isinstance(services, list) and len(services) == 1
    service = services[0]
    assert isinstance(service, dict)
    return service


def test_blueprint_points_to_docker_and_readiness_probe() -> None:
    service = _service()
    assert service["type"] == "web"
    assert service["runtime"] == "docker"
    assert service["dockerfilePath"] == "./deploy/Dockerfile"
    assert service["dockerContext"] == "."
    assert service["healthCheckPath"] == "/api/ready"
    assert service["plan"] == "free"


def test_blueprint_keeps_secrets_out_of_repository() -> None:
    service = _service()
    env = {item["key"]: item for item in service["envVars"]}
    for key in ("NVIDIA_API_KEY", "CIVIL_QA_ADMIN_PASSWORD"):
        assert env[key].get("sync") is False
        assert "value" not in env[key]
    assert env["PORT"]["value"] == "10000"


def test_blueprint_declares_expected_runtime_switches() -> None:
    service = _service()
    env = {item["key"]: item for item in service["envVars"]}
    assert env["CIVIL_QA_RETRIEVAL_PROFILE"]["value"] == "onnx"
    assert env["CIVIL_QA_VECTOR"]["value"] == "1"
    assert env["CIVIL_QA_RERANK"]["value"] == "1"
    assert env["CIVIL_QA_OBS"]["value"] == "1"
    assert env["CIVIL_QA_COOKIE_SECURE"]["value"] == "1"


def test_docker_runtime_has_port_and_readiness_wiring() -> None:
    docker = DOCKERFILE.read_text(encoding="utf-8")
    entrypoint = ENTRYPOINT.read_text(encoding="utf-8")
    assert "ENTRYPOINT [\"/usr/local/bin/docker-entrypoint.sh\"]" in docker
    assert "EXPOSE 8000" in docker
    assert "/api/ready" in docker
    assert "--host 0.0.0.0" in entrypoint
    assert '--port "${PORT}"' in entrypoint
    assert "app.api.server:app" in entrypoint


def test_container_context_excludes_credentials_and_runtime_databases() -> None:
    ignored = DOCKERIGNORE.read_text(encoding="utf-8")
    for pattern in (".env", ".env.*", "**/*.db", "**/bootstrap_admin.txt", "logs/"):
        assert pattern in ignored


def test_api_deploy_script_reads_secret_values_from_environment() -> None:
    script = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    for key in ("RENDER_API_KEY", "NVIDIA_API_KEY", "CIVIL_QA_ADMIN_PASSWORD", "GHCR_PAT"):
        assert f'"${{{key}:?' in script or f'os.environ["{key}"]' in script
    assert "echo $NVIDIA_API_KEY" not in script
    assert "echo $CIVIL_QA_ADMIN_PASSWORD" not in script


def test_image_deploy_script_matches_blueprint_runtime_switches() -> None:
    script = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    assert '{"key": "CIVIL_QA_OBS", "value": "1"}' in script
    assert '{"key": "CIVIL_QA_RETRIEVAL_PROFILE", "value": "onnx"}' in script
    assert '{"key": "CIVIL_QA_VECTOR", "value": "1"}' in script
    assert '{"key": "CIVIL_QA_RERANK", "value": "1"}' in script
    assert '"key": "CIVIL_QA_OBS", "value": "0"' not in script
    assert '"key": "CIVIL_QA_VECTOR", "value": "0"' not in script
    assert '"key": "CIVIL_QA_RERANK", "value": "0"' not in script


def test_deploy_script_does_not_put_credentials_in_process_arguments() -> None:
    script = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    assert 'Authorization: Bearer $RENDER_API_KEY' not in script
    assert 'CURL_CONFIG="$TMPD/curl.conf"' in script
    assert 'GHCR_PAT="$GHCR_PAT"' in script
    assert "python - <<'PY'" in script

