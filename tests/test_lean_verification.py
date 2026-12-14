"""Lean 4 formal verification checks and Python-to-Lean spec parity tests."""

import os
import pwd
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from radsim.bounded_cache import BoundedCache
from radsim.context_budget import ContextBudget
from radsim.learning.buffer import LearningEventBuffer
from radsim.prompt_cache import estimate_tokens, plan_system_cache
from radsim.rate_limiter import RateLimiter, RateLimitExceeded
from radsim.tool_scheduler import plan_parallel_group

FORMAL_DIR = Path(__file__).resolve().parent.parent / "formal"
PROOF_FILES = sorted((FORMAL_DIR / "RadSimProofs").glob("*.lean"))
FORBIDDEN_PROOF_TOKENS = re.compile(r"\b(sorry|admit|axiom)\b")


def _find_lake() -> tuple[str, Path] | None:
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    for candidate_home in (Path.home(), real_home):
        elan_dir = candidate_home / ".elan"
        elan_lake = elan_dir / "bin" / "lake"
        if elan_lake.is_file():
            return str(elan_lake), elan_dir
    found = shutil.which("lake")
    if found:
        return found, real_home / ".elan"
    return None


def test_lean_proof_suite_exists_and_has_no_sorry_or_axiom():
    assert len(PROOF_FILES) == 5
    for proof_file in PROOF_FILES:
        text = proof_file.read_text(encoding="utf-8")
        # Strip line comments (`-- ...`) and block comments (`/- ... -/`) before checking
        stripped = re.sub(r"/-.*?-/", "", text, flags=re.DOTALL)
        stripped = re.sub(r"--.*", "", stripped)
        assert not FORBIDDEN_PROOF_TOKENS.search(stripped), (
            f"Forbidden proof placeholder found in {proof_file.name}"
        )


def test_lean_kernel_verifies_all_performance_proofs():
    located = _find_lake()
    if located is None:
        pytest.skip("Lean 4 (lake) not installed in this environment")
    lake, elan_home = located

    env = {**os.environ, "ELAN_HOME": str(elan_home)}
    result = subprocess.run(
        [lake, "build"],
        cwd=FORMAL_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, f"lake build failed:\n{result.stdout}\n{result.stderr}"


def test_python_implementations_match_lean_proven_bounds():
    # ContextBudget: prune_preserves_three_quarters & prune_headroom_at_most_quarter
    budget = ContextBudget(
        model_context_tokens=200_000,
        configured_input_tokens=80_000,
        output_reserve_tokens=16_000,
        recovery_tokens=50_000,
        remaining_session_input_tokens=60_000,
    )
    assert budget.effective_input_tokens == 60_000
    assert budget.effective_input_tokens - budget.prune_target_tokens <= budget.effective_input_tokens // 4
    assert 4 * budget.prune_target_tokens >= 3 * budget.effective_input_tokens

    # BoundedCache: setMany_preserves_capacity & get_increments_total_lookups
    cache = BoundedCache(max_entries=4)
    for i in range(25):
        cache.set(f"k{i}", i)
        assert cache.stats()["entries"] <= 4
    before = cache.hits + cache.misses
    cache.get("k24")
    assert cache.hits + cache.misses == before + 1

    # ParallelScheduler: worker_count_bounded & every_planned_call_is_safe_and_unconfirmed
    calls = [
        {"name": "read_file", "input": {"file_path": "a.py"}},
        {"name": "grep_search", "input": {"pattern": "x"}},
        {"name": "write_file", "input": {"file_path": "b.py", "content": "1"}},
        {"name": "read_file", "input": {"file_path": "c.py"}},
    ]
    plan = plan_parallel_group(
        calls,
        needs_confirmation=lambda _n, _i: False,
        environ={"RADSIM_PARALLEL_TOOLS": "1"},
        max_workers=2,
    )
    assert plan.indexes == (0, 1)
    assert plan.worker_count <= 2

    # LearningBuffer: requeue_preserves_bound & discardOverflow_conserves_events
    class _FailingStore:
        def append_many(self, _batch):
            raise OSError("disk full")

    buf = LearningEventBuffer(_FailingStore(), flush_threshold=2, max_pending=3)
    buf._requeue([object(), object(), object(), object(), object()])
    assert buf.pending_count <= 3
    assert buf.pending_count + buf.dropped_events == 5

    # PromptCache & RateLimiter: estimateTokens_monotone & rate_limiter_blocks_at_cap
    assert estimate_tokens("") == 0
    assert estimate_tokens("a") == 1
    assert estimate_tokens("a" * 10) <= estimate_tokens("a" * 40)
    plan_cache = plan_system_cache(
        "x" * 200,
        model="claude-opus-4-8",
        tool_schema_tokens=0,
        environ={"RADSIM_PROMPT_CACHING": "1"},
    )
    assert plan_cache.is_cached is False

    rl = RateLimiter(max_calls_per_turn=2, cooldown_ms=0)
    rl.check()
    with pytest.raises(RateLimitExceeded):
        rl.check()
