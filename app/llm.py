"""One structured Claude call, shared by the judge, the letter drafter and the claim check."""

from __future__ import annotations

import json
import sys

from app.retrieve import _client

# Models that accept the server-side refusal fallback (Haiku has none).
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}


def structured(model: str, system: str, message: str, schema: dict, label: str,
               usage_log: list | None = None, max_tokens: int = 16000) -> dict:
    """Call `model` with a JSON-schema output format and return the parsed object."""
    extra = {}
    if model in FALLBACK_MODELS:
        # If the model declines on a safety classifier, the API re-runs the
        # request on a fallback model inside the same call.
        extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    response = _client().beta.messages.create(
        model=model,
        max_tokens=max_tokens,  # thinking counts toward this
        system=system,
        messages=[{"role": "user", "content": message}],
        output_config={"format": {"type": "json_schema", "schema": schema}},
        **extra,
    )
    if response.stop_reason in ("max_tokens", "refusal"):
        raise RuntimeError(f"{label} stopped early: {response.stop_reason}")
    usage = response.usage
    print(f"  {label}: {usage.input_tokens} in / {usage.output_tokens} out tokens ({response.model})",
          file=sys.stderr)
    if usage_log is not None:
        usage_log.append({"model": response.model, "input": usage.input_tokens,
                          "output": usage.output_tokens})
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)
