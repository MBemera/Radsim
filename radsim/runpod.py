"""RunPod GPU pod management and OpenAI-compatible inference helpers for RadSim.

Lets you launch a RunPod GPU pod serving a local/open-weight model (vLLM,
SGLang, Ollama, etc.) or point RadSim at an existing RunPod Pod proxy /
Serverless vLLM endpoint and use it directly as `--provider runpod`.

Zero external dependencies: talks to RunPod's GraphQL API and OpenAI `/models`
endpoints with Python's standard library.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from typing import Any

RUNPOD_GRAPHQL_URL = "https://api.runpod.io/graphql"
DEFAULT_RUNPOD_PORT = 8000
DEFAULT_VLLM_IMAGE = "vllm/vllm-openai:latest"
DEFAULT_GPU_TYPE = "NVIDIA GeForce RTX 4090"
DEFAULT_RUNPOD_MODEL = "Qwen/Qwen2.5-Coder-32B-Instruct"
DEFAULT_HTTP_TIMEOUT = 20

_POD_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{4,64}$")
_SAFE_URL_SCHEMES = ("https://", "http://")


class RunPodError(RuntimeError):
    """Raised when a RunPod API call or configuration check fails."""


def build_pod_proxy_url(pod_id: str, port: int = DEFAULT_RUNPOD_PORT) -> str:
    """Build the OpenAI-compatible RunPod proxy base URL for a GPU pod."""
    cleaned = (pod_id or "").strip()
    if not _POD_ID_PATTERN.match(cleaned):
        raise RunPodError(f"Invalid RunPod pod ID: {pod_id!r}")
    port_num = int(port)
    if not 1 <= port_num <= 65535:
        raise RunPodError(f"Invalid port: {port}")
    return f"https://{cleaned}-{port_num}.proxy.runpod.net/v1"


def build_serverless_url(endpoint_id: str) -> str:
    """Build the OpenAI-compatible RunPod Serverless vLLM base URL."""
    cleaned = (endpoint_id or "").strip()
    if not _POD_ID_PATTERN.match(cleaned):
        raise RunPodError(f"Invalid RunPod endpoint ID: {endpoint_id!r}")
    return f"https://api.runpod.ai/v2/{cleaned}/openai/v1"


def normalize_base_url(url: str) -> str:
    """Validate and normalize an OpenAI-compatible inference base URL."""
    cleaned = (url or "").strip().rstrip("/")
    if not cleaned.startswith(_SAFE_URL_SCHEMES):
        raise RunPodError("RunPod base URL must start with https:// or http://")
    if not cleaned.endswith("/v1"):
        cleaned = f"{cleaned}/v1"
    return cleaned


def load_runpod_settings() -> dict[str, Any]:
    """Read saved RunPod connection settings from ~/.radsim/settings.json."""
    from .config import load_settings_file

    settings = load_settings_file()
    raw = settings.get("runpod")
    return dict(raw) if isinstance(raw, dict) else {}


def save_runpod_settings(
    *,
    base_url: str | None = None,
    pod_id: str | None = None,
    endpoint_id: str | None = None,
    port: int | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Persist RunPod GPU connection metadata in ~/.radsim/settings.json."""
    from .config import CONFIG_DIR, SETTINGS_FILE, load_settings_file
    from .persistence import atomic_write_json

    settings = load_settings_file()
    current = dict(settings.get("runpod", {})) if isinstance(settings.get("runpod"), dict) else {}
    if base_url is not None:
        current["base_url"] = normalize_base_url(base_url)
    if pod_id is not None:
        current["pod_id"] = pod_id.strip()
    if endpoint_id is not None:
        current["endpoint_id"] = endpoint_id.strip()
    if port is not None:
        current["port"] = int(port)
    if model is not None:
        current["model"] = model.strip()

    settings["runpod"] = current
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_json(SETTINGS_FILE, settings)
    return current


def resolve_runpod_api_key(api_key_override: str | None = None) -> str | None:
    """Resolve RUNPOD_API_KEY from explicit arg, ~/.radsim/.env, or environment."""
    if api_key_override and api_key_override.strip():
        return api_key_override.strip()

    from .config import load_env_file

    env_cfg = load_env_file()
    candidate = env_cfg.get("keys", {}).get("RUNPOD_API_KEY")
    if candidate and not candidate.lower().startswith("paste_your"):
        return candidate.strip()

    env_val = os.getenv("RUNPOD_API_KEY", "").strip()
    return env_val or None


def resolve_runpod_base_url(base_url_override: str | None = None) -> str | None:
    """Resolve the active RunPod OpenAI-compatible inference base URL.

    Priority:
      1. Explicit override
      2. RUNPOD_BASE_URL env var
      3. RUNPOD_ENDPOINT_ID env var (Serverless vLLM)
      4. RUNPOD_POD_ID (+ optional RUNPOD_PORT) env var (GPU Pod proxy)
      5. Saved ~/.radsim/settings.json `runpod` block
    """
    if base_url_override and base_url_override.strip():
        return normalize_base_url(base_url_override)

    env_base = os.getenv("RUNPOD_BASE_URL", "").strip()
    if env_base:
        return normalize_base_url(env_base)

    env_endpoint = os.getenv("RUNPOD_ENDPOINT_ID", "").strip()
    if env_endpoint:
        return build_serverless_url(env_endpoint)

    env_pod = os.getenv("RUNPOD_POD_ID", "").strip()
    if env_pod:
        port = int(os.getenv("RUNPOD_PORT", str(DEFAULT_RUNPOD_PORT)))
        return build_pod_proxy_url(env_pod, port)

    saved = load_runpod_settings()
    if saved.get("base_url"):
        return normalize_base_url(str(saved["base_url"]))
    if saved.get("endpoint_id"):
        return build_serverless_url(str(saved["endpoint_id"]))
    if saved.get("pod_id"):
        return build_pod_proxy_url(
            str(saved["pod_id"]),
            int(saved.get("port", DEFAULT_RUNPOD_PORT)),
        )
    return None


def _graphql_request(
    query: str,
    variables: dict[str, Any] | None = None,
    *,
    api_key: str | None = None,
    timeout: int = DEFAULT_HTTP_TIMEOUT,
) -> dict[str, Any]:
    """Execute one authenticated RunPod GraphQL request."""
    token = resolve_runpod_api_key(api_key)
    if not token:
        raise RunPodError(
            "RUNPOD_API_KEY is required. Run `radsim login runpod` or set RUNPOD_API_KEY."
        )

    body = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
    req = urllib.request.Request(
        RUNPOD_GRAPHQL_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "RadSim-RunPod/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")[:300]
        raise RunPodError(f"RunPod API HTTP {exc.code}: {detail or exc.reason}") from None
    except urllib.error.URLError as exc:
        raise RunPodError(f"Could not reach RunPod API: {exc.reason}") from None
    except (OSError, ValueError) as exc:
        raise RunPodError(f"RunPod API error: {exc}") from None

    if payload.get("errors"):
        messages = "; ".join(
            str(err.get("message", err)) for err in payload["errors"] if isinstance(err, dict)
        )
        raise RunPodError(f"RunPod GraphQL error: {messages or payload['errors']}")
    return payload.get("data") or {}


def validate_api_key(api_key: str) -> tuple[bool, str]:
    """Verify a RUNPOD_API_KEY against RunPod's GraphQL API."""
    try:
        data = _graphql_request("query { myself { id } }", api_key=api_key, timeout=10)
        if isinstance(data.get("myself"), dict) and data["myself"].get("id"):
            return True, "ok"
        return False, "unexpected response from RunPod API"
    except RunPodError as exc:
        return False, str(exc)


def list_gpu_types(*, api_key: str | None = None, min_vram_gb: int = 0) -> list[dict[str, Any]]:
    """List RunPod GPU types with VRAM and hourly pricing."""
    query = """
    query GpuTypes {
      gpuTypes {
        id
        displayName
        memoryInGb
        secureCloud
        communityCloud
        securePrice
        communityPrice
      }
    }
    """
    data = _graphql_request(query, api_key=api_key)
    gpus = []
    for item in data.get("gpuTypes") or []:
        if not isinstance(item, dict):
            continue
        vram = int(item.get("memoryInGb") or 0)
        if vram < min_vram_gb:
            continue
        gpus.append(
            {
                "id": item.get("id", ""),
                "name": item.get("displayName") or item.get("id", ""),
                "vram_gb": vram,
                "secure_price_hr": item.get("securePrice"),
                "community_price_hr": item.get("communityPrice"),
                "secure_cloud": bool(item.get("secureCloud")),
                "community_cloud": bool(item.get("communityCloud")),
            }
        )
    gpus.sort(key=lambda g: (g["vram_gb"], g["community_price_hr"] or g["secure_price_hr"] or 999))
    return gpus


def _extract_ssh_endpoint(runtime: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract public SSH ip/port from a RunPod pod runtime payload."""
    if not isinstance(runtime, dict):
        return None
    for port in runtime.get("ports") or []:
        if isinstance(port, dict) and port.get("privatePort") == 22 and port.get("isIpPublic"):
            return {"ip": port.get("ip"), "port": port.get("publicPort")}
    return None


def list_pods(*, api_key: str | None = None) -> list[dict[str, Any]]:
    """List all RunPod GPU pods on the account with proxy URLs and SSH metadata."""
    query = """
    query MyselfPods {
      myself {
        pods {
          id
          name
          desiredStatus
          costPerHr
          gpuCount
          imageName
          ports
          machine {
            gpuDisplayName
          }
          runtime {
            uptimeInSeconds
            ports {
              ip
              isIpPublic
              privatePort
              publicPort
              type
            }
          }
        }
      }
    }
    """
    data = _graphql_request(query, api_key=api_key)
    raw_pods = (data.get("myself") or {}).get("pods") or []
    pods = []
    for pod in raw_pods:
        if not isinstance(pod, dict) or not pod.get("id"):
            continue
        pod_id = pod["id"]
        runtime = pod.get("runtime")
        machine = pod.get("machine") or {}
        pods.append(
            {
                "id": pod_id,
                "name": pod.get("name", ""),
                "status": pod.get("desiredStatus", "UNKNOWN"),
                "running": runtime is not None,
                "gpu": machine.get("gpuDisplayName", "unknown"),
                "gpu_count": pod.get("gpuCount", 1),
                "cost_per_hr": pod.get("costPerHr"),
                "image": pod.get("imageName", ""),
                "uptime_seconds": (runtime or {}).get("uptimeInSeconds", 0),
                "openai_base_url": build_pod_proxy_url(pod_id, DEFAULT_RUNPOD_PORT),
                "ssh": _extract_ssh_endpoint(runtime),
            }
        )
    return pods


def create_pod(
    *,
    name: str = "radsim-gpu",
    gpu_type_id: str = DEFAULT_GPU_TYPE,
    model: str | None = None,
    image: str | None = None,
    gpu_count: int = 1,
    volume_gb: int = 40,
    container_disk_gb: int = 30,
    port: int = DEFAULT_RUNPOD_PORT,
    cloud_type: str = "ALL",
    vllm_args: str = "",
    hf_token: str | None = None,
    save_connection: bool = True,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Deploy an on-demand RunPod GPU pod (optionally serving a local model via vLLM)."""
    chosen_image = image or DEFAULT_VLLM_IMAGE
    docker_args = ""
    if model and not image:
        docker_args = (
            f"--model {model} --host 0.0.0.0 --port {int(port)} "
            "--enable-auto-tool-choice --tool-call-parser hermes"
        )
        if vllm_args.strip():
            docker_args = f"{docker_args} {vllm_args.strip()}"
    elif vllm_args.strip():
        docker_args = vllm_args.strip()

    env_list: list[dict[str, str]] = []
    resolved_hf = hf_token or os.getenv("HF_TOKEN") or os.getenv("HUGGING_FACE_HUB_TOKEN")
    if resolved_hf:
        env_list.append({"key": "HUGGING_FACE_HUB_TOKEN", "value": resolved_hf})

    mutation = """
    mutation DeployPod($input: PodFindAndDeployOnDemandInput!) {
      podFindAndDeployOnDemand(input: $input) {
        id
        name
        desiredStatus
        costPerHr
        imageName
        machine {
          gpuDisplayName
        }
      }
    }
    """
    pod_input: dict[str, Any] = {
        "cloudType": cloud_type,
        "gpuCount": int(gpu_count),
        "volumeInGb": int(volume_gb),
        "containerDiskInGb": int(container_disk_gb),
        "gpuTypeId": gpu_type_id,
        "name": name,
        "imageName": chosen_image,
        "ports": f"{int(port)}/http,22/tcp",
        "volumeMountPath": "/workspace",
    }
    if docker_args:
        pod_input["dockerArgs"] = docker_args
    if env_list:
        pod_input["env"] = env_list

    data = _graphql_request(mutation, {"input": pod_input}, api_key=api_key)
    pod = data.get("podFindAndDeployOnDemand")
    if not isinstance(pod, dict) or not pod.get("id"):
        raise RunPodError("RunPod did not return a pod ID. Try another GPU type or cloud_type.")

    pod_id = pod["id"]
    base_url = build_pod_proxy_url(pod_id, port)
    if save_connection:
        save_runpod_settings(base_url=base_url, pod_id=pod_id, port=port, model=model)

    return {
        "id": pod_id,
        "name": pod.get("name", name),
        "status": pod.get("desiredStatus", "CREATED"),
        "gpu": (pod.get("machine") or {}).get("gpuDisplayName") or gpu_type_id,
        "gpu_count": int(gpu_count),
        "cost_per_hr": pod.get("costPerHr"),
        "image": pod.get("imageName", chosen_image),
        "model": model,
        "openai_base_url": base_url,
    }


def manage_pod(
    pod_id: str,
    action: str,
    *,
    gpu_count: int = 1,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Start (resume), stop, or terminate a RunPod GPU pod."""
    cleaned_id = (pod_id or "").strip()
    if not _POD_ID_PATTERN.match(cleaned_id):
        raise RunPodError(f"Invalid RunPod pod ID: {pod_id!r}")

    normalized = (action or "").strip().lower()
    if normalized == "stop":
        mutation = """
        mutation StopPod($input: PodStopInput!) {
          podStop(input: $input) { id desiredStatus }
        }
        """
        data = _graphql_request(mutation, {"input": {"podId": cleaned_id}}, api_key=api_key)
        result = data.get("podStop") or {}
        return {"id": cleaned_id, "action": "stop", "status": result.get("desiredStatus", "EXITED")}

    if normalized in ("start", "resume"):
        mutation = """
        mutation ResumePod($input: PodResumeInput!) {
          podResume(input: $input) { id desiredStatus costPerHr }
        }
        """
        data = _graphql_request(
            mutation,
            {"input": {"podId": cleaned_id, "gpuCount": int(gpu_count)}},
            api_key=api_key,
        )
        result = data.get("podResume") or {}
        return {
            "id": cleaned_id,
            "action": "start",
            "status": result.get("desiredStatus", "RUNNING"),
            "cost_per_hr": result.get("costPerHr"),
            "openai_base_url": build_pod_proxy_url(cleaned_id, DEFAULT_RUNPOD_PORT),
        }

    if normalized == "terminate":
        mutation = """
        mutation TerminatePod($input: PodTerminateInput!) {
          podTerminate(input: $input)
        }
        """
        _graphql_request(mutation, {"input": {"podId": cleaned_id}}, api_key=api_key)
        return {"id": cleaned_id, "action": "terminate", "status": "TERMINATED"}

    raise RunPodError(f"Unsupported pod action '{action}'. Use: start, stop, terminate.")


def discover_models(
    base_url: str | None = None,
    *,
    api_key: str | None = None,
    timeout: int = 10,
) -> list[str]:
    """Query GET <base_url>/models to discover local models served on the GPU."""
    resolved_url = resolve_runpod_base_url(base_url)
    if not resolved_url:
        return []

    headers = {"Accept": "application/json", "User-Agent": "RadSim-RunPod/1.0"}
    token = resolve_runpod_api_key(api_key)
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(f"{resolved_url}/models", headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError):
        return []

    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []
    return [
        str(entry["id"])
        for entry in items
        if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"]
    ]


def connect_pod(
    target: str,
    *,
    port: int = DEFAULT_RUNPOD_PORT,
    model: str | None = None,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Point RadSim at a RunPod pod ID, serverless endpoint, or full OpenAI base URL."""
    cleaned = (target or "").strip()
    if not cleaned:
        raise RunPodError("Provide a RunPod pod ID, endpoint ID, or base URL.")

    pod_id: str | None = None
    endpoint_id: str | None = None
    if cleaned.startswith(_SAFE_URL_SCHEMES):
        base_url = normalize_base_url(cleaned)
    elif cleaned.startswith("endpoint:"):
        endpoint_id = cleaned.split(":", 1)[1].strip()
        base_url = build_serverless_url(endpoint_id)
    else:
        pod_id = cleaned
        base_url = build_pod_proxy_url(pod_id, port)

    discovered = discover_models(base_url, api_key=api_key)
    selected_model = model or (discovered[0] if discovered else None)

    saved = save_runpod_settings(
        base_url=base_url,
        pod_id=pod_id,
        endpoint_id=endpoint_id,
        port=port,
        model=selected_model,
    )
    from .config import save_last_model_selection

    if selected_model:
        save_last_model_selection("runpod", selected_model)

    return {
        "base_url": saved["base_url"],
        "pod_id": pod_id,
        "endpoint_id": endpoint_id,
        "model": selected_model,
        "discovered_models": discovered,
    }


def exec_on_pod(
    pod_id: str,
    command: str,
    *,
    timeout: int = 120,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Run a shell command on a running RunPod GPU pod via its public SSH port."""
    if not shutil.which("ssh"):
        raise RunPodError("`ssh` binary not found in PATH.")

    pods = list_pods(api_key=api_key)
    target = next((pod for pod in pods if pod["id"] == pod_id), None)
    if target is None:
        raise RunPodError(f"RunPod pod '{pod_id}' not found on this account.")
    ssh_info = target.get("ssh")
    if not ssh_info or not ssh_info.get("ip") or not ssh_info.get("port"):
        raise RunPodError(
            f"Pod '{pod_id}' has no public SSH port (22/tcp). "
            "Ensure the pod is running with 22/tcp exposed."
        )

    ssh_cmd = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-p",
        str(ssh_info["port"]),
        f"root@{ssh_info['ip']}",
        command,
    ]
    completed = subprocess.run(
        ssh_cmd,
        capture_output=True,
        text=True,
        timeout=max(1, int(timeout)),
        check=False,
    )
    return {
        "pod_id": pod_id,
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }
