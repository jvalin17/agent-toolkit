"""Which model a tier is. Read from ``models.json``, the one place that names a product.

Code asks for a tier ("cheap", "mid", "expensive", "highest") and gets the
name the agent tool takes, or the id the provider's API takes.

Standard library only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

TIERS = ("cheap", "mid", "expensive", "highest")  # from the least able to the most
DEFAULT_PROVIDER = "anthropic"

_TABLE = json.loads((Path(__file__).resolve().parent / "models.json").read_text(encoding="utf-8"))


def name(tier: str, provider: str = DEFAULT_PROVIDER) -> str:
    """The tier's model, or the next tier's when the provider has none there."""
    for one in TIERS[TIERS.index(tier):]:
        if provider in _TABLE["tiers"][one]:
            return _TABLE["tiers"][one][provider]
    raise KeyError(f"no model for tier {tier} of {provider} in roles/models.json")


def names(tiers: List[str]) -> List[str]:
    """Every provider's model of these tiers, in the order of the tiers."""
    return [model for tier in tiers for model in _TABLE["tiers"][tier].values()]


def known_names() -> List[str]:
    return list(_TABLE["ids"])


def model_id(model: str) -> str:
    """What the provider's API is sent: for a tier, for a name in the table, or the text itself."""
    return _TABLE["ids"].get(name(model) if model in TIERS else model, model)


def tier_of(model: str) -> Optional[str]:
    """The tier of a model given by its id, by name or by another id that holds the name; None when it is not in the table."""
    model = (model or "").lower()
    texts = [(text.lower(), tier) for tier in TIERS for one in _TABLE["tiers"][tier].values() for text in (one, model_id(one))]
    found = [(len(text), tier) for text, tier in texts if text in model]
    return max(found)[1] if found else None  # the longest: one name can sit inside another model's id
