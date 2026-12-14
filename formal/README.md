# RadSim Formal Verification (Lean 4)

Machine-checked Lean 4 proofs verifying RadSim's core performance, memory-bound,
concurrency, and termination guarantees across **all natural-number inputs**
(zero `sorry`s, zero `axiom`s, zero external dependencies).

## Verified Modules

| Lean Module | Python Mirror | Proven Outcomes |
| --- | --- | --- |
| `RadSimProofs/ContextBudget.lean` | `radsim/context_budget.py` | Effective cap never exceeds provider/configured/session bounds; pruning always preserves >= 75% usable context and caps recovery headroom at <= 25%. |
| `RadSimProofs/BoundedCache.lean` | `radsim/bounded_cache.py` | LRU cache strictly stays `<= cap` across arbitrary write sequences (O(cap) memory bound); `get` increments `hits + misses` by 1; `clear` preserves lifetime counters; `evictions` is monotonic. |
| `RadSimProofs/ParallelScheduler.lean` | `radsim/tool_scheduler.py` | Disabled mode and order-sensitive hooks never schedule parallel groups; worker pool is strictly bounded by `min(max(1, maxWorkers), groupSize)`; every scheduled call is strictly `parallelSafe && !needsConfirmation` in the leading prefix. |
| `RadSimProofs/LearningBuffer.lean` | `radsim/learning/buffer.py` | Pending queue never exceeds `maxPending` across adds or failed-flush requeues; overflow trimming conserves `pending + dropped`; batching at threshold `T >= 1` strictly reduces SQLite commit count (`<= n`). |
| `RadSimProofs/PromptCache.lean` | `radsim/prompt_cache.py`, `radsim/rate_limiter.py` | Token estimation is monotone and positive for non-empty input; prompt cache breakpoints fire iff enabled, supported, and meeting minimum prefix tokens; `RateLimiter` strictly decreases remaining turn calls and blocks at cap. |

## Running

```bash
cd formal && lake build
```
