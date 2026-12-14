/-
  Formal verification of RadSim's context budget invariants
  (mirrors radsim/context_budget.py).

  Every theorem is machine-checked by the Lean 4 kernel with zero `sorry`s,
  proving bounds for all natural-number inputs rather than finite random samples.
-/

namespace RadSim.ContextBudget

structure Budget where
  modelContext : Nat
  configuredInput : Nat
  outputReserve : Nat
  recoveryTokens : Nat
  remainingSession : Option Nat
  deriving Repr, DecidableEq

/-- Model context remaining after reserving space for model output. -/
def providerInputTokens (b : Budget) : Nat :=
  b.modelContext - b.outputReserve

/-- Narrowest cap across provider context, configured limit, and session budget. -/
def effectiveInputTokens (b : Budget) : Nat :=
  let base := providerInputTokens b
  let withConfig := if b.configuredInput > 0 then min base b.configuredInput else base
  match b.remainingSession with
  | none => withConfig
  | some rem => min withConfig rem

/-- Post-prune target leaving bounded recovery headroom (at most 25% of effective cap). -/
def pruneTargetTokens (b : Budget) : Nat :=
  let eff := effectiveInputTokens b
  let recovery := min b.recoveryTokens (eff / 4)
  eff - recovery

theorem effective_le_provider (b : Budget) :
    effectiveInputTokens b ≤ providerInputTokens b := by
  unfold effectiveInputTokens
  cases h : b.remainingSession with
  | none =>
    simp only
    split <;> omega
  | some rem =>
    simp only
    split <;> omega

theorem effective_le_configured (b : Budget) (hcfg : b.configuredInput > 0) :
    effectiveInputTokens b ≤ b.configuredInput := by
  unfold effectiveInputTokens
  dsimp only
  simp only [hcfg, ↓reduceIte]
  cases b.remainingSession with
  | none => dsimp only; omega
  | some rem => dsimp only; omega

theorem effective_le_session (b : Budget) (rem : Nat)
    (hrem : b.remainingSession = some rem) :
    effectiveInputTokens b ≤ rem := by
  unfold effectiveInputTokens
  dsimp only
  rw [hrem]
  dsimp only
  omega

theorem provider_plus_reserve_eq_model (b : Budget) (h : b.outputReserve ≤ b.modelContext) :
    providerInputTokens b + b.outputReserve = b.modelContext := by
  unfold providerInputTokens
  omega

theorem prune_target_le_effective (b : Budget) :
    pruneTargetTokens b ≤ effectiveInputTokens b := by
  unfold pruneTargetTokens
  dsimp only
  omega

theorem prune_headroom_at_most_quarter (b : Budget) :
    effectiveInputTokens b - pruneTargetTokens b ≤ effectiveInputTokens b / 4 := by
  unfold pruneTargetTokens
  dsimp only
  omega

theorem prune_preserves_three_quarters (b : Budget) :
    4 * pruneTargetTokens b ≥ 3 * effectiveInputTokens b := by
  unfold pruneTargetTokens
  dsimp only
  omega

end RadSim.ContextBudget
