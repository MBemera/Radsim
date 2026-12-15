"""Tests for RunPod GPU pod management, local model inference, and lazy startup."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from radsim import api_client, config, runpod
from radsim.tool_router import route_tool_schemas
from radsim.tools import TOOL_DEFINITIONS, execute_tool


def _isolate_radsim_home(monkeypatch, tmp_path: Path):
    cfg_dir = tmp_path / ".radsim"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config, "SETTINGS_FILE", cfg_dir / "settings.json")
    monkeypatch.setattr(config, "ENV_FILE", cfg_dir / ".env")
    for var in (
        "RUNPOD_API_KEY",
        "RUNPOD_BASE_URL",
        "RUNPOD_ENDPOINT_ID",
        "RUNPOD_POD_ID",
        "RUNPOD_PORT",
        "RADSIM_PROVIDER",
        "RADSIM_MODEL",
        "RADSIM_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    return cfg_dir


def test_url_builders_and_validation():
    assert runpod.build_pod_proxy_url("abc123xyz", 8000) == "https://abc123xyz-8000.proxy.runpod.net/v1"
    assert runpod.build_serverless_url("ep_999") == "https://api.runpod.ai/v2/ep_999/openai/v1"
    assert runpod.normalize_base_url("https://pod-8000.proxy.runpod.net") == "https://pod-8000.proxy.runpod.net/v1"
    assert runpod.normalize_base_url("https://pod-8000.proxy.runpod.net/v1/") == "https://pod-8000.proxy.runpod.net/v1"

    with pytest.raises(runpod.RunPodError):
        runpod.build_pod_proxy_url("bad pod id!", 8000)
    with pytest.raises(runpod.RunPodError):
        runpod.normalize_base_url("ftp://example.com")


def test_base_url_resolution_priority(monkeypatch, tmp_path):
    _isolate_radsim_home(monkeypatch, tmp_path)
    assert runpod.resolve_runpod_base_url() is None

    runpod.save_runpod_settings(pod_id="savedpod1", port=8000, model="Qwen/Qwen2.5-Coder-32B-Instruct")
    assert runpod.resolve_runpod_base_url() == "https://savedpod1-8000.proxy.runpod.net/v1"

    monkeypatch.setenv("RUNPOD_POD_ID", "envpod22")
    assert runpod.resolve_runpod_base_url() == "https://envpod22-8000.proxy.runpod.net/v1"

    monkeypatch.setenv("RUNPOD_ENDPOINT_ID", "ep_server1")
    assert runpod.resolve_runpod_base_url() == "https://api.runpod.ai/v2/ep_server1/openai/v1"

    monkeypatch.setenv("RUNPOD_BASE_URL", "http://127.0.0.1:8000")
    assert runpod.resolve_runpod_base_url() == "http://127.0.0.1:8000/v1"


def test_create_pod_launches_vllm_and_saves_connection(monkeypatch, tmp_path):
    _isolate_radsim_home(monkeypatch, tmp_path)
    captured = {}

    def fake_graphql(query, variables=None, **kwargs):
        captured["variables"] = variables
        return {
            "podFindAndDeployOnDemand": {
                "id": "pod_gpu_42",
                "name": "coder-box",
                "desiredStatus": "RUNNING",
                "costPerHr": 0.44,
                "imageName": "vllm/vllm-openai:latest",
                "machine": {"gpuDisplayName": "NVIDIA A100 80GB PCIe"},
            }
        }

    monkeypatch.setattr(runpod, "_graphql_request", fake_graphql)

    pod = runpod.create_pod(
        name="coder-box",
        gpu_type_id="NVIDIA A100 80GB PCIe",
        model="Qwen/Qwen2.5-Coder-32B-Instruct",
    )

    assert pod["id"] == "pod_gpu_42"
    assert pod["openai_base_url"] == "https://pod_gpu_42-8000.proxy.runpod.net/v1"
    pod_input = captured["variables"]["input"]
    assert "--model Qwen/Qwen2.5-Coder-32B-Instruct" in pod_input["dockerArgs"]
    assert "--enable-auto-tool-choice" in pod_input["dockerArgs"]
    assert "8000/http,22/tcp" == pod_input["ports"]

    saved = runpod.load_runpod_settings()
    assert saved["pod_id"] == "pod_gpu_42"
    assert saved["base_url"] == "https://pod_gpu_42-8000.proxy.runpod.net/v1"
    assert saved["model"] == "Qwen/Qwen2.5-Coder-32B-Instruct"


def test_connect_pod_discovers_served_model_and_configures_radsim(monkeypatch, tmp_path):
    _isolate_radsim_home(monkeypatch, tmp_path)
    monkeypatch.setattr(
        runpod,
        "discover_models",
        lambda base_url, **kwargs: ["Qwen/Qwen3-Coder-30B-A3B-Instruct"],
    )

    info = runpod.connect_pod("mygpu99", port=8000)
    assert info["base_url"] == "https://mygpu99-8000.proxy.runpod.net/v1"
    assert info["model"] == "Qwen/Qwen3-Coder-30B-A3B-Instruct"

    loaded = config.load_config(provider_override="runpod")
    assert loaded.provider == "runpod"
    assert loaded.model == "Qwen/Qwen3-Coder-30B-A3B-Instruct"
    assert loaded.api_key == "EMPTY"


def test_runpod_client_wires_openai_sdk_to_gpu_endpoint(monkeypatch, tmp_path):
    import openai

    _isolate_radsim_home(monkeypatch, tmp_path)
    monkeypatch.setenv("RUNPOD_POD_ID", "gpupod77")
    recorded = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            recorded.update(kwargs)

    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    client = api_client.create_client("runpod", "rp_key_test", model="local/coder-32b")

    assert isinstance(client, api_client.RunPodClient)
    assert client.model == "local/coder-32b"
    assert recorded["base_url"] == "https://gpupod77-8000.proxy.runpod.net/v1"
    assert recorded["api_key"] == "rp_key_test"


def test_runpod_tools_and_capability_routing(monkeypatch, tmp_path):
    _isolate_radsim_home(monkeypatch, tmp_path)
    monkeypatch.setattr(
        runpod,
        "list_gpu_types",
        lambda min_vram_gb=0, **kw: [
            {"id": "NVIDIA A100 80GB PCIe", "name": "A100 80GB", "vram_gb": 80, "community_price_hr": 1.19}
        ],
    )

    res = execute_tool("runpod_list_gpus", {"min_vram_gb": 48})
    assert res["success"] is True
    assert res["count"] == 1

    decision = route_tool_schemas(TOOL_DEFINITIONS, "launch a local model on a runpod gpu with vllm")
    assert "runpod_gpu" in decision.group_names
    assert "runpod_create_pod" in decision.tool_names


def test_exec_on_pod_uses_public_ssh_port(monkeypatch):
    monkeypatch.setattr(
        runpod,
        "list_pods",
        lambda **kw: [
            {
                "id": "pod_ssh_1",
                "ssh": {"ip": "203.0.113.10", "port": 22123},
            }
        ],
    )
    monkeypatch.setattr(runpod.shutil, "which", lambda name: "/usr/bin/ssh")
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="NVIDIA A100\n", stderr="")

    monkeypatch.setattr(runpod.subprocess, "run", fake_run)

    result = runpod.exec_on_pod("pod_ssh_1", "nvidia-smi --query-gpu=name --format=csv,noheader")
    assert result["returncode"] == 0
    assert "NVIDIA A100" in result["stdout"]
    assert "root@203.0.113.10" in calls[0]
    assert "22123" in calls[0]


def test_lazy_imports_keep_heavy_subsystems_out_of_boot():
    """Importing radsim.agent must not eagerly pull in rich, learning, commands, or PowerShell."""
    code = (
        "import sys, radsim.agent\n"
        "loaded = set(sys.modules)\n"
        "forbidden = [\n"
        "  'rich.console', 'rich.progress', 'rich.table',\n"
        "  'radsim.learning.store', 'radsim.learning.retrieval', 'radsim.learning.events',\n"
        "  'radsim.tools.powershell_analysis', 'radsim.commands_learning',\n"
        "  'radsim.commands_metadata', 'openai',\n"
        "]\n"
        "bad = [m for m in forbidden if m in loaded]\n"
        "assert not bad, f'Eagerly imported bloat modules: {bad}'\n"
        "print(len([m for m in loaded if m.startswith('radsim.')]))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
