"""Build a data provider from the ``provider`` / ``provider_params`` config keys.

Knowing which class goes with which provider name is source-specific, so it
lives here in the provider layer and not in the orchestrator. 
"""

from collections.abc import Mapping
from typing import Any

from hydrobot.providers.horizons import HorizonsProvider, HorizonsProviderConfig

PROVIDER_NAMES = ("horizons",)


def build_provider(config: Mapping[str, Any]):
    """Build the provider a config asks for.
    
    The caller owns the provider: build it once, reuse it for every read, and
    close it when finished (``with build_provider(config) as provider:``).

    Parameters
    ----------
    config : Mapping
        Needs ``provider`` (the provider's name, e.g. ``horizons``) and
        ``provider_params`` (the settings for that provider). Other keys are
        ignored, so a whole run config can be passed.

    Returns
    -------
    DataProvider

    Raises
    ------
    ValueError
        Īf ``provider`` or ``provider_params`` is missing, or ``provider`` is
        not a known provider.
    pydantic.ValidationError
        If ``provider_params`` is not valid for that provider.
    """
    name = config.get("provider")
    if name is None:
        raise ValueError(
            "The config has no 'provider' key, so there is no way to know where "
            f"data comes from. Known providers: {list(PROVIDER_NAMES)}."
        )
    if name not in PROVIDER_NAMES:
        raise ValueError(
            f"Unknown data provider {name!r}. Known providers: {list(PROVIDER_NAMES)}."
        )   
    params = config.get("provider_params")
    if not isinstance(params, Mapping):
        raise ValueError(
            f"The config needs a 'provider_params' block for provider {name!r}, "
            f"but it is {params!r}."
        )

    # Only one provider exists so far. Add a branch here for the next.
    return HorizonsProvider(HorizonsProviderConfig(**params))
