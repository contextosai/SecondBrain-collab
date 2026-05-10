"""Local HuggingFace model provider using the transformers library."""

from __future__ import annotations

import os
import threading
from typing import Any, Iterator

from .base import LLMProvider, ProviderResult, StreamEvent
from .cost import estimate_cost_usd

# Override with SB_HF_MODEL env var or --model flag.
DEFAULT_HF_MODEL = "Qwen/Qwen2.5-7B-Instruct"
DEFAULT_MAX_NEW_TOKENS = 1024


class HuggingFaceProvider(LLMProvider):
    """Run any HuggingFace instruct model locally via transformers.

    Default: Qwen/Qwen2.5-7B-Instruct
    Override: SB_HF_MODEL env var or --model Qwen/Qwen3-8B (or any HF model id).

    Device selection (automatic):
      CUDA available  → device_map="auto" (multi-GPU)
      Apple MPS       → mps
      fallback        → cpu

    Generation params can be tuned via env vars:
      SB_HF_MAX_TOKENS   int  (default 1024)
      SB_HF_TEMPERATURE  float (default 0.7)
      SB_HF_TOP_P        float (default 0.9)
    """

    def __init__(self, model: str | None = None):
        self.model_id = (model or os.environ.get("SB_HF_MODEL") or DEFAULT_HF_MODEL).strip()
        self._model: Any = None
        self._tokenizer: Any = None
        self._load_lock = threading.Lock()

    @property
    def name(self) -> str:
        return f"huggingface:{self.model_id}"

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _ensure_loaded(self) -> tuple[Any, Any]:
        """Lazy-load model + tokenizer once; cache on self."""
        if self._model is not None:
            return self._model, self._tokenizer
        with self._load_lock:
            if self._model is not None:
                return self._model, self._tokenizer
            try:
                import torch
                from transformers import AutoModelForCausalLM, AutoTokenizer
            except ImportError as exc:
                raise RuntimeError(
                    "transformers and torch are required for the huggingface provider.\n"
                    "Install with:\n"
                    "  .venv/bin/pip install transformers torch accelerate"
                ) from exc

            tokenizer = AutoTokenizer.from_pretrained(self.model_id, trust_remote_code=True)

            if torch.cuda.is_available():
                device_map: str | None = "auto"
                move_to: str | None = None
                dtype = torch.bfloat16
            elif (
                getattr(getattr(torch, "backends", None), "mps", None)
                and torch.backends.mps.is_available()
            ):
                device_map = None
                move_to = "mps"
                dtype = torch.float16
            else:
                device_map = None
                move_to = "cpu"
                dtype = torch.float32

            model = AutoModelForCausalLM.from_pretrained(
                self.model_id,
                torch_dtype=dtype,
                device_map=device_map,
                trust_remote_code=True,
            )
            if move_to is not None:
                model = model.to(move_to)
            model.eval()

            self._tokenizer = tokenizer
            self._model = model
        return self._model, self._tokenizer

    def _gen_params(self, tokenizer: Any, inputs: dict[str, Any]) -> dict[str, Any]:
        return {
            **inputs,
            "max_new_tokens": int(os.environ.get("SB_HF_MAX_TOKENS", DEFAULT_MAX_NEW_TOKENS)),
            "do_sample": True,
            "temperature": float(os.environ.get("SB_HF_TEMPERATURE", 0.7)),
            "top_p": float(os.environ.get("SB_HF_TOP_P", 0.9)),
            "pad_token_id": tokenizer.eos_token_id,
        }

    def _build_prompt(self, tokenizer: Any, messages: list[dict[str, Any]]) -> dict[str, Any]:
        """Apply the model's chat template and tokenize."""

        hf_messages = _to_hf_messages(messages)
        text: str = tokenizer.apply_chat_template(
            hf_messages,
            tokenize=False,
            add_generation_prompt=True,
        )
        device = next(self._model.parameters()).device
        inputs = tokenizer(text, return_tensors="pt")
        return {k: v.to(device) for k, v in inputs.items()}

    # ------------------------------------------------------------------
    # LLMProvider interface
    # ------------------------------------------------------------------

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 120,
    ) -> ProviderResult:
        import torch

        model, tokenizer = self._ensure_loaded()
        inputs = self._build_prompt(tokenizer, messages)
        input_len: int = inputs["input_ids"].shape[1]

        with torch.no_grad():
            output_ids = model.generate(**self._gen_params(tokenizer, inputs))

        generated_ids = output_ids[0][input_len:]
        response_text: str = tokenizer.decode(generated_ids, skip_special_tokens=True).strip()

        return ProviderResult(
            text=response_text,
            input_tokens=input_len,
            output_tokens=len(generated_ids),
            cost_usd=estimate_cost_usd(
                self.model_id, input_tokens=input_len, output_tokens=len(generated_ids)
            ),
        )

    def generate_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        timeout_s: int = 120,
    ) -> Iterator[StreamEvent]:
        import torch
        from transformers import TextIteratorStreamer

        model, tokenizer = self._ensure_loaded()
        inputs = self._build_prompt(tokenizer, messages)

        streamer = TextIteratorStreamer(
            tokenizer,
            skip_prompt=True,
            skip_special_tokens=True,
        )
        gen_kwargs = {**self._gen_params(tokenizer, inputs), "streamer": streamer}

        def _run() -> None:
            with torch.no_grad():
                model.generate(**gen_kwargs)

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()

        for token_text in streamer:
            if token_text:
                yield StreamEvent(type="text_delta", text=token_text)

        thread.join(timeout=timeout_s)
        yield StreamEvent(type="done", usage_available=False)


# ------------------------------------------------------------------
# Message format helpers
# ------------------------------------------------------------------


def _to_hf_messages(messages: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Convert the agent harness message format to HF chat template format.

    Tool call messages are flattened into text so local models that don't
    support native function calling still receive the context.
    """
    raw: list[dict[str, str]] = []
    for msg in messages:
        role = msg.get("role", "")
        content = str(msg.get("content", ""))

        if role in ("system", "user", "assistant"):
            raw.append({"role": role, "content": content})
        elif role == "assistant_tool_calls":
            tool_calls = msg.get("tool_calls", [])
            names = ", ".join(tc.get("name", "?") for tc in tool_calls)
            raw.append({"role": "assistant", "content": f"[Calling tools: {names}]"})
        elif role == "tool":
            raw.append({"role": "user", "content": f"[Tool result]: {content}"})

    # Merge consecutive same-role messages — many chat templates require alternation.
    merged: list[dict[str, str]] = []
    for msg in raw:
        if merged and merged[-1]["role"] == msg["role"]:
            merged[-1] = {
                "role": msg["role"],
                "content": merged[-1]["content"] + "\n" + msg["content"],
            }
        else:
            merged.append(dict(msg))
    return merged
