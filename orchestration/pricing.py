"""Model rate table and the cost of one LLM call (DEC-212, DEC-216).

The table maps a model id to its price in USD per million tokens. It is read
from a JSON file when a run starts and validated with Pydantic, so an invalid
table stops the run before any model is invoked (as the loop settings do,
DEC-180).

Typical usage example:

    rates = load_rates(Path("docs/rates.json"))
    cost = rates.cost("openai/gpt-4.1-mini", prompt=1000, cached=400, completion=500)
"""

import json
import logging
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

logger = logging.getLogger(__name__)

TOKENS_PER_RATE_UNIT = 1_000_000


class RatesError(ValueError):
    """Raised when the rate table cannot be read or is not valid."""


class ModelRate(BaseModel):
    """Price of one model, in USD per million tokens.

    Attributes:
        prompt: Price of a prompt token not served from the cache.
        completion: Price of a completion token.
        cached_prompt: Price of a prompt token served from the cache; None
            when the provider has no cache price, so cached tokens are
            priced as prompt tokens (DEC-216).
        checked_on: Date the prices were last checked (IMP-025).
    """
    model_config = ConfigDict(extra="forbid", frozen=True)

    prompt: float = Field(ge=0)
    completion: float = Field(ge=0)
    cached_prompt: float | None = Field(default=None, ge=0)
    checked_on: str | None = None


class RateTable(BaseModel):
    """The validated rates of every priced model.

    Attributes:
        models: Model id to its rate.
        source: File the table was read from, named in warnings.
    """
    model_config = ConfigDict(frozen=True)

    models: dict[str, ModelRate]
    source: str = ""

    def cost(self, model: str, prompt: int, cached: int, completion: int) -> float | None:
        """Returns the USD cost of one call, or None when the model has no rate.

        The cost is ``(prompt - cached) * prompt rate + cached * cached rate
        + completion * completion rate``. Cached tokens above the prompt
        tokens are capped at the prompt tokens, with a WARNING (DEC-216).

        Args:
            model: Model id of the call.
            prompt: Prompt tokens, cached ones included.
            cached: Prompt tokens served from the cache.
            completion: Completion tokens.

        Returns:
            The cost in USD; None if the table has no rate for the model.
        """
        rate = self.models.get(model)
        if rate is None:
            return None
        if cached > prompt:
            logger.warning(
                "%s: %d cached tokens exceed the %d prompt tokens; counting %d",
                model, cached, prompt, prompt,
            )
            cached = prompt
        cached_rate = rate.prompt if rate.cached_prompt is None else rate.cached_prompt
        total = (prompt - cached) * rate.prompt + cached * cached_rate + completion * rate.completion
        return total / TOKENS_PER_RATE_UNIT


def load_rates(path: Path) -> RateTable:
    """Returns the rate table read from a JSON file.

    The file is an object that maps each model id to its ``prompt`` and
    ``completion`` rates and, optionally, ``cached_prompt`` and
    ``checked_on``.

    Args:
        path: Rate file.

    Returns:
        The validated table.

    Raises:
        RatesError: If the file is missing, is not valid JSON or has a rate
            that is negative, missing or unknown; the message names the file
            and the model and field at fault.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:  # DEC-211: a rate file that is not UTF-8 is a RatesError too
        raise RatesError(f"{path}: cannot read the rate file ({exc})") from exc
    except json.JSONDecodeError as exc:
        raise RatesError(f"{path}: the rate file is not valid JSON ({exc})") from exc
    try:
        return RateTable.model_validate({"models": raw, "source": str(path)})
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in err['loc'][1:])}: {err['msg']}" for err in exc.errors()
        )
        raise RatesError(f"{path}: invalid rates ({problems})") from exc
