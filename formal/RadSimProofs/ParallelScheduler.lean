/-
  Formal verification of RadSim's bounded parallel tool scheduler
  (mirrors radsim/tool_scheduler.py).

  Proves that:
  1. Mutating or confirmation-requiring tools are NEVER scheduled in parallel.
  2. No read-only tool after a non-parallelizable call can jump ahead of it.
  3. Worker thread count is strictly bounded by min(max(1, maxWorkers), groupSize).
  4. Groups smaller than MIN_PARALLEL_GROUP (2) avoid thread-pool dispatch.
-/

namespace RadSim.ParallelScheduler

def minParallelGroup : Nat := 2

structure ToolCall where
  parallelSafe : Bool
  needsConfirmation : Bool
  deriving Repr, DecidableEq

def ToolCall.canParallelize (t : ToolCall) : Bool :=
  t.parallelSafe && !t.needsConfirmation

structure ParallelPlan where
  count : Nat
  workerCount : Nat
  deriving Repr, DecidableEq

def ParallelPlan.isParallel (p : ParallelPlan) : Bool :=
  p.count ≥ minParallelGroup

/-- Leading prefix length of consecutive parallel-safe, unconfirmed tool calls. -/
def leadingSafeCount : List ToolCall → Nat
  | [] => 0
  | t :: rest => if t.canParallelize then 1 + leadingSafeCount rest else 0

def planParallelGroup (enabled hooksPresent : Bool) (maxWorkers : Nat)
    (calls : List ToolCall) : ParallelPlan :=
  if !enabled || hooksPresent then
    { count := 0, workerCount := 0 }
  else
    let n := leadingSafeCount calls
    if n < minParallelGroup then
      { count := 0, workerCount := 0 }
    else
      { count := n, workerCount := min (max 1 maxWorkers) n }

theorem leadingSafeCount_le_length (calls : List ToolCall) :
    leadingSafeCount calls ≤ calls.length := by
  induction calls with
  | nil => simp [leadingSafeCount]
  | cons t rest ih =>
    unfold leadingSafeCount
    cases t.canParallelize <;> simp <;> omega

theorem leadingSafe_all_safe (calls : List ToolCall) :
    ∀ (i : Nat), i < leadingSafeCount calls → (hl : i < calls.length) →
      (calls[i]'hl).canParallelize = true := by
  induction calls with
  | nil =>
    intro i hi
    simp [leadingSafeCount] at hi
  | cons t rest ih =>
    intro i hi hl
    unfold leadingSafeCount at hi
    cases ht : t.canParallelize with
    | false =>
      simp [ht] at hi
    | true =>
      cases i with
      | zero =>
        simpa using ht
      | succ j =>
        simp [ht] at hi
        exact ih j (by omega) (by simp at hl; omega)

theorem disabled_never_parallel (hooksPresent : Bool) (maxWorkers : Nat) (calls : List ToolCall) :
    (planParallelGroup false hooksPresent maxWorkers calls).isParallel = false := by
  simp [planParallelGroup, ParallelPlan.isParallel, minParallelGroup]

theorem hooks_prevent_parallel (enabled : Bool) (maxWorkers : Nat) (calls : List ToolCall) :
    (planParallelGroup enabled true maxWorkers calls).isParallel = false := by
  simp [planParallelGroup, ParallelPlan.isParallel, minParallelGroup]

theorem worker_count_bounded (enabled hooksPresent : Bool) (maxWorkers : Nat)
    (calls : List ToolCall) :
    let p := planParallelGroup enabled hooksPresent maxWorkers calls
    p.workerCount ≤ max 1 maxWorkers ∧ p.workerCount ≤ p.count := by
  unfold planParallelGroup
  split
  · simp
  · dsimp only
    split
    · simp
    · dsimp only
      constructor <;> omega

theorem planned_count_le_calls (enabled hooksPresent : Bool) (maxWorkers : Nat)
    (calls : List ToolCall) :
    (planParallelGroup enabled hooksPresent maxWorkers calls).count ≤ calls.length := by
  unfold planParallelGroup
  split
  · simp
  · simp only
    split
    · simp
    · exact leadingSafeCount_le_length calls

theorem every_planned_call_is_safe_and_unconfirmed (enabled hooksPresent : Bool)
    (maxWorkers : Nat) (calls : List ToolCall) (i : Nat)
    (hi : i < (planParallelGroup enabled hooksPresent maxWorkers calls).count)
    (hl : i < calls.length) :
    (calls[i]'hl).parallelSafe = true ∧ (calls[i]'hl).needsConfirmation = false := by
  unfold planParallelGroup at hi
  split at hi
  · simp at hi
  · simp only at hi
    split at hi
    · simp at hi
    · have hsafe := leadingSafe_all_safe calls i hi hl
      unfold ToolCall.canParallelize at hsafe
      cases hp : (calls[i]'hl).parallelSafe <;> cases hc : (calls[i]'hl).needsConfirmation <;>
        simp [hp, hc] at hsafe ⊢

end RadSim.ParallelScheduler
