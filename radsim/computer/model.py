"""The one model that controls the screen.

Computer use in RadSim always runs on DeepSeek V4.1 Flash 1214 (released
14 December 2026), whatever model the rest of RadSim uses. There is no
setting, flag or command to change it: the main model hands screen work
to this model, and /live talks to it directly.

The model is pinned through OpenRouter, because OpenRouter gives the
1214 checkpoint its own fixed id. DeepSeek's own API only has the moving
name `deepseek-flash`, which will point to newer checkpoints later.
"""

COMPUTER_USE_MODEL_NAME = "DeepSeek V4.1 Flash 1214"
COMPUTER_USE_PROVIDER = "openrouter"
COMPUTER_USE_MODEL_ID = "deepseek/deepseek-v4.1-flash-1214"
COMPUTER_USE_KEY_NAME = "OPENROUTER_API_KEY"


class ComputerModelUnavailable(RuntimeError):
    """The pinned computer-use model cannot be reached (no key)."""


def computer_use_client(timeout=120):
    """A client for the pinned model. Raises ComputerModelUnavailable."""
    from ..api_client import OpenRouterClient
    from ..config import get_provider_api_key

    api_key = get_provider_api_key(COMPUTER_USE_PROVIDER)
    if not api_key:
        raise ComputerModelUnavailable(
            f"Computer use runs only on {COMPUTER_USE_MODEL_NAME}, through OpenRouter. "
            f"Add {COMPUTER_USE_KEY_NAME} to ~/.radsim/.env (or your environment) to use it."
        )
    class PinnedComputerClient(OpenRouterClient):
        """OpenRouter, fixed to the pinned model, tuned for fast steps."""

        # Set by LiveAgent: one key per live run, so OpenRouter keeps the run
        # on one host and DeepSeek's prompt cache on that host is reused.
        session_key = None

        @property
        def model(self):
            return COMPUTER_USE_MODEL_ID

        @model.setter
        def model(self, _value):
            # Fixed by the user's rule: screen control never switches model.
            pass

        def _apply_reasoning(self, kwargs):
            # Screen steps are short: skip the long thinking phase so the
            # first action comes sooner, and ask OpenRouter for the fastest host.
            kwargs["model"] = COMPUTER_USE_MODEL_ID
            kwargs["extra_body"] = {
                **kwargs.get("extra_body", {}),
                "reasoning": {"enabled": False},
                "provider": {"sort": "latency"},
            }
            if self.session_key:
                kwargs["extra_body"]["session_id"] = self.session_key
            return kwargs

    return PinnedComputerClient(api_key, model=COMPUTER_USE_MODEL_ID, timeout=timeout)


def check_pinned(client):
    """Refuse any client that is not the pinned model (defence in depth)."""
    if getattr(client, "model", None) != COMPUTER_USE_MODEL_ID:
        raise ComputerModelUnavailable(
            f"Computer use only runs on {COMPUTER_USE_MODEL_NAME} ({COMPUTER_USE_MODEL_ID}), "
            f"not {getattr(client, 'model', 'this model')!r}."
        )
