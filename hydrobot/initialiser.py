"""Build a Processor, and the provider it reads from, out of a config.

The Processor itself never reads files or builds providers (see
ARCHITECTURE.md section 2); this module is the glue that does.

Typical use::

    processor, ann = initialise_from_yaml("hydrobot_yaml_config_ap.yaml")
    try:
        processor.load_data(processor.from_date, processor.to_date)
        ...
    finally:
        processor.provider.close()

``initialise_from_yaml`` builds the provider, so the caller must close it.
"""

from collections.abc import Mapping
from typing import Any

from annalist.annalist import Annalist

from hydrobot.data_sources import DATA_FAMILY_DICT
from hydrobot.io import read_yaml_config
from hydrobot.processors.do_processor import DOProcessor
from hydrobot.processors.processor import Processor
from hydrobot.processors.rf_processor import RFProcessor
from hydrobot.providers.factory import build_provider

# Families with a Processor subclass. Every other family uses ``Processor``.
_PROCESSOR_CLASSES = {
    "dissolved_oxygen": DOProcessor,
    "rainfall": RFProcessor,
}

# Subclasses still on the old constructor (processor slice 2). Remove a family
# from here when its subclass takes ``(run config, provider)``.
_NOT_YET_MIGRATED = frozenset(_PROCESSOR_CLASSES)

def processor_class(data_family: str | None) -> type[Processor]:
    """Pick the Processor class for a data family.

    Parameters
    ----------
    data_family : str or None
        A key of ``DATA_FAMILY_DICT``. None is accepted so that the Processor
        itself can report every missing key at once.

    Raises
    ------
    KeyError
        If the family is not recognised.
    NotImplementedError
        If the family's Processor has not been moved to the provider-based
        constructor yet.
    """
    if data_family is None:
        return Processor
    if data_family not in DATA_FAMILY_DICT:
        raise KeyError(
            f"'data_family' was set to {data_family!r}, which is not recognised. "
            f"Available families are: {list(DATA_FAMILY_DICT)}"
        )
    if data_family in _NOT_YET_MIGRATED:
        raise NotImplementedError(
            f"The {data_family!r} Processor has not been moved to the "
            "provider-based constructor yet (processor slice 2, see "
            "ARCHITECTURE.md section 10)."
        )
    return _PROCESSOR_CLASSES.get(data_family, Processor)


def build_processor(run_config: Mapping[str, Any], provider) -> Processor:
    """Build the Processor for a run config. Reads nothing, opens nothing.

    Parameters
    ----------
    run_config : Mapping
        A complete run config (see ``Processor``).
    provider : DataProvider
        Where the processor reads from. The caller still owns it.

    Raises
    ------
    KeyError, NotImplementedError
        See ``processor_class``.
    ValueError
        From ``Processor``, if keys are missing or the dates are wrong.
    """
    return processor_class(run_config.get("data_family"))(dict(run_config), provider)


def configure_annalist(config: Mapping[str, Any]) -> Annalist:
    """Set up the audit log, which every Processor method needs.

    Processor methods are logged, and refuse to run until Annalist is set up.
    Reads ``analyst_name`` (required), ``logfile`` and ``format.file`` /
    ``format.stream`` (all optional).

    Raises
    ------
    ValueError
        If ``analyst_name`` is missing.
    """
    if not config.get("analyst_name"):
        raise ValueError(
            "The config needs an 'analyst_name': it goes in every audit log entry."
        )
    log_format = config.get("format") or {}
    ann = Annalist()
    ann.configure(
        logfile=config.get("logfile"),
        analyst_name=config["analyst_name"],
        stream_format_str=log_format.get("stream"),
        file_format_str=log_format.get("file"),
    )
    return ann


def initialise_from_yaml(yaml_path: str) -> tuple[Processor, Annalist]:
    """Build the processor for one run config file.

    The file holds a complete run config, a ``provider`` and
    ``provider_params`` block, and the Annalist settings. This does not read
    any data: call ```load_data`` for that. Nothing is looked up or filled in
    either, so ``from_date`` and ``to_date`` must already be in the file.

    Nothing is left open if building fails. If it works, the provider is open
    and belongs to the caller: close it with ```processor.provider.close()``.

    Parameters
    ----------
    yaml_path : str
        Path to the YAML file.

    Returns
    -------
    Processor, Annalist
        The Processor suited to the file's ```data_family``, and the Annalist
        that was configured (the old initialiser returned both too).
    """
    config = read_yaml_config(yaml_path)
    ann = configure_annalist(config)
    provider = build_provider(config)
    try:
        return build_processor(config, provider), ann
    except BaseException:
        provider.close()
        raise
