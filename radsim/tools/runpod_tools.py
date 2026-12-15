"""RunPod GPU management and remote execution tools for RadSim."""

from .. import runpod


def runpod_list_gpus(min_vram_gb=0):
    """List available RunPod GPU types, VRAM, and hourly pricing."""
    try:
        gpus = runpod.list_gpu_types(min_vram_gb=int(min_vram_gb or 0))
        return {"success": True, "gpus": gpus, "count": len(gpus)}
    except runpod.RunPodError as error:
        return {"success": False, "error": str(error)}


def runpod_list_pods():
    """List RunPod GPU pods on the account with proxy URLs and SSH info."""
    try:
        pods = runpod.list_pods()
        return {"success": True, "pods": pods, "count": len(pods)}
    except runpod.RunPodError as error:
        return {"success": False, "error": str(error)}


def runpod_create_pod(
    name="radsim-gpu",
    gpu_type_id=runpod.DEFAULT_GPU_TYPE,
    model="",
    image="",
    gpu_count=1,
    volume_gb=40,
    port=runpod.DEFAULT_RUNPOD_PORT,
    vllm_args="",
    cloud_type="ALL",
):
    """Launch a RunPod GPU pod (optionally serving a local model via vLLM)."""
    try:
        pod = runpod.create_pod(
            name=name or "radsim-gpu",
            gpu_type_id=gpu_type_id or runpod.DEFAULT_GPU_TYPE,
            model=(model or "").strip() or None,
            image=(image or "").strip() or None,
            gpu_count=int(gpu_count or 1),
            volume_gb=int(volume_gb or 40),
            port=int(port or runpod.DEFAULT_RUNPOD_PORT),
            vllm_args=vllm_args or "",
            cloud_type=cloud_type or "ALL",
        )
        return {"success": True, "pod": pod}
    except runpod.RunPodError as error:
        return {"success": False, "error": str(error)}


def runpod_manage_pod(pod_id, action, gpu_count=1):
    """Start, stop, or terminate a RunPod GPU pod."""
    try:
        result = runpod.manage_pod(pod_id, action, gpu_count=int(gpu_count or 1))
        return {"success": True, **result}
    except runpod.RunPodError as error:
        return {"success": False, "error": str(error)}


def runpod_exec(pod_id, command, timeout=120):
    """Execute a shell command on a running RunPod GPU pod over SSH."""
    try:
        result = runpod.exec_on_pod(pod_id, command, timeout=int(timeout or 120))
        return {
            "success": result["returncode"] == 0,
            **result,
        }
    except runpod.RunPodError as error:
        return {"success": False, "error": str(error)}
