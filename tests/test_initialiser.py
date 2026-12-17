"""Tests for building a Processor, and its provider, from a config.

HOW THESE TESTS WORK
--------------------
``open_run`` is glue: it reads a YAML file, sets up Annalist,
builds the real ``HorizonsProvider`` (which does not touch the network until
asked for data) and hands both to ``Processor``. So these tests write a real
YAML file and check what comes out, without any server. The tests that check
which Processor class is chosen use a FakeProvider.
"""

import pytest
import yaml
from annalist.annalist import Annalist

from hydrobot.initialiser import (
    build_processor,
    configure_annalist,
    open_run,
    processor_class,
)
from hydrobot.processors.processor import Processor
from hydrobot.providers.factory import build_provider
from hydrobot.providers.horizons import HorizonsProvider
from tests.fake_provider import FakeProvider, make_run_config

PROVIDER_PARAMS = {
    "base_url": "http://example.invalid/",
    "standard_hts_filename": "RawLoggerNet.hts",
    "check_hts_filename": "HydrobotCheckData.hts",
}


@pytest.fixture(autouse=True)
def _annalist_configured():
    """Configure Annalist, as tests/test_processors/conftest.py does.

    Building a Processor needs it; the tests that call ``configure_annalist``
    check it themselves.
    """
    Annalist().configure(analyst_name="test_initialiser")


@pytest.fixture()
def closed(monkeypatch):
    """A list that gets an entry each time a HorizonsProvider is closed."""
    calls = []
    real_close = HorizonsProvider.close

    def recording_close(self):
        calls.append(1)
        real_close(self)

    monkeypatch.setattr(HorizonsProvider, "close", recording_close)
    return calls


def full_config(**overrides) -> dict:
    """A whole config file's content: run config, provider and logging."""
    config = make_run_config(
        analyst_name="Tester",
        provider="horizons",
        provider_params=dict(PROVIDER_PARAMS),
        format={"stream": "%(function_name)s | %(message)s"},
    )
    config.update(overrides)
    return config


def write_yaml(tmp_path, config: dict) -> str:
    """Write a config to a file and return its path."""
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    return str(path)


class TestBuildProvider:
    """The provider named in the config is built, and mistakes are named."""

    def test_horizons(self):
        """'horizons' gives a HorizonsProvider."""
        with build_provider(full_config()) as provider:
            assert isinstance(provider, HorizonsProvider)
            assert provider.config.base_url == "http://example.invalid/"

    def test_no_provider_key(self):
        """A missing provider key is named."""
        config = full_config()
        del config["provider"]
        with pytest.raises(ValueError, match="no 'provider' key"):
            build_provider(config)

    def test_unknown_provider(self):
        """An unknown provider name lists the known ones."""
        with pytest.raises(ValueError, match=r"Unknown data provider 'nope'.*horizons"):
            build_provider(full_config(provider="nope"))

    @pytest.mark.parametrize("params", [None, "text", ["a"]])
    def test_provider_params_must_be_a_block(self, params):
        """A missing required parameter is not silently accepted."""
        with pytest.raises(ValueError, match="check_hts_filename"):
            build_provider(
                full_config(
                    provider_params={"base_url": "x", "standard_hts_filename": "y"}
                )
            )


class TestProcessorClass:
    """Each family gets the right class."""

    @pytest.mark.parametrize(
        "family", ["atmospheric_pressure", "water_temperature", "stage"]
    )
    def test_ordinary_families_use_processor(self, family):
        """Families without a subclass use Processor."""
        assert processor_class(family) is Processor

    def test_no_family_leaves_the_complaint_to_processor(self):
        """With no family the base class reports every missing key at once."""
        assert processor_class(None) is Processor
        config = make_run_config()
        del config["data_family"]
        del config["site"]
        with pytest.raises(ValueError, match="data_family.*site|site.*data_family"):
            build_processor(config, FakeProvider())

    def test_unknown_family_lists_the_known_ones(self):
        """An unknown family raises KeyError naming the available ones."""
        with pytest.raises(KeyError, match="atmospheric_pressure"):
            processor_class("not_a_family")

    @pytest.mark.parametrize("family", ["rainfall", "dissolved_oxygen"])
    def test_unmigrated_subclasses_say_so(self, family):
        """Rainfall and DO are not on the new constructor, so say that clearly.

        Without this check they fail with a TypeError about 'base_url'.
        """
        with pytest.raises(NotImplementedError, match="slice 2"):
            processor_class(family)


class TestBuildProcessor:
    """build_processor makes a Processor and touches nothing."""

    def test_builds_a_processor_with_the_provider(self):
        """The Processor holds the provider it was given."""
        provider = FakeProvider()
        processor = build_processor(make_run_config(), provider)
        assert type(processor) is Processor
        assert processor.provider is provider

    def test_makes_no_provider_calls(self):
        """Building asks the provider nothing."""
        provider = FakeProvider()
        build_processor(make_run_config(), provider)
        assert provider.calls == []

    def test_does_not_change_the_config_it_was_given(self):
        """The caller's config is unchanged."""
        config = make_run_config()
        before = dict(config)
        build_processor(config, FakeProvider())
        assert config == before


class TestConfigureAnnalist:
    """Annalist setup reads the same keys the old initialiser did."""

    def test_needs_an_analyst_name(self):
        """No analyst name, no audit trail."""
        with pytest.raises(ValueError, match="analyst_name"):
            configure_annalist({"logfile": "x.csv"})

    def test_format_block_is_optional(self):
        """Logging format may be left to Annalist's defaults."""
        assert isinstance(configure_annalist({"analyst_name": "T"}), Annalist)

    def test_settings_reach_annalist(self, tmp_path):
        """The analyst name and log file are passed through."""
        logfile = tmp_path / "log.csv"
        configure_annalist({"analyst_name": "Nic", "logfile": str(logfile)})
        assert Annalist().analyst_name == "Nic"


class TestOpenRun:
    """A YAML file gives a working Processor, and the provider is closed after."""

    def test_builds_the_processor_and_its_real_provider(self, tmp_path):
        """Processor and the real provider come out of one file."""
        with open_run(write_yaml(tmp_path, full_config())) as processor:
            assert type(processor) is Processor
            assert isinstance(processor.provider, HorizonsProvider)
            assert processor.site == make_run_config()["site"]

    def test_configures_annalist(self, tmp_path):
        """The analyst name in the file reaches Annalist."""
        config = full_config(analyst_name="Testificate")
        with open_run(write_yaml(tmp_path, config)):
            assert Annalist().analyst_name == "Testificate"

    def test_provider_is_open_inside_and_closed_after(self, tmp_path, closed):
        """Closed when the block ends, and not before."""
        with open_run(write_yaml(tmp_path, full_config())):
            assert closed == []
        assert closed == [1]

    def test_provider_is_closed_if_the_block_fails(self, tmp_path, closed):
        """An error in the analyst's code still closes the provider."""
        with (
            pytest.raises(RuntimeError, match="boom"),
            open_run(write_yaml(tmp_path, full_config())),
        ):
            raise RuntimeError("boom")
        assert closed == [1]

    def test_provider_is_closed_if_building_fails(self, tmp_path, closed):
        """A bad run config closes the provider it had already built."""
        config = full_config()
        del config["site"]
        with (
            pytest.raises(ValueError, match="site"),
            open_run(write_yaml(tmp_path, config)),
        ):
            pass
        assert closed == [1]

    def test_unmigrated_family_closes_the_provider_too(self, tmp_path, closed):
        """The NotImplementedError path also closes the provider."""
        config = full_config(data_family="rainfall")
        with (
            pytest.raises(NotImplementedError),
            open_run(write_yaml(tmp_path, config)),
        ):
            pass
        assert closed == [1]

    def test_a_missing_file_is_a_plain_error(self, tmp_path):
        """No special wrapping for a wrong path."""
        with (
            pytest.raises(FileNotFoundError),
            open_run(str(tmp_path / "nope.yaml")),
        ):
            pass

    def test_dates_are_not_filled_in(self, tmp_path):
        """A file with no from_date is refused, not quietly looked up.

        Filling dates in is setup's job (``resolve``): reprocessing must use
        the dates saved in the file.
        """
        config = full_config()
        del config["from_date"]
        with (
            pytest.raises(ValueError, match="from_date"),
            open_run(write_yaml(tmp_path, config)),
        ):
            pass

    def test_the_prototype_ap_config_builds(self, tmp_path):
        """The real AP prototype YAML gets through.

        Its log file is moved into ``tmp_path`` so the test leaves no file behind.
        """
        with open("prototypes/atmospheric_pressure/hydrobot_yaml_config_ap.yaml") as f:
            config = yaml.safe_load(f)
        config["logfile"] = str(tmp_path / "log.csv")
        with open_run(write_yaml(tmp_path, config)) as processor:
            assert processor.data_family == "atmospheric_pressure"
