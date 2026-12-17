"""The FakeProvider against the provider contract.

The Fake stands in for a real provider in most tests, so it has to follow the
same rules. When the Horizons provider gains check sources it gets a test file
like this one, with its own ``case`` fixture.
"""

from datetime import datetime

import pytest

from hydrobot.providers.protocol import SupportsCheckSources
from tests.fake_provider import SITE, FakeProvider, make_check_source
from tests.provider_contract import CheckSourceContract, SourceCase


def a_provider() -> FakeProvider:
    """A fake with two sources: SOE (a series, with a param) and INS (extras)."""
    return FakeProvider(
        check_sources={
            "SOE": make_check_source(
                [("2025-01-01 09:00", 1009.0, ""), ("2025-01-01 10:00", 1010.0, "ok")]
            ),
            "INS": make_check_source(
                [("2025-01-01 09:30", 1011.0, "wet day")],
                **{"Logger Baro": [1008.5]},
            ),
        },
        check_source_params={"SOE": {"measurement"}, "INS": set()},
        sites={SITE},
    )


class TestFakeProviderCheckSources(CheckSourceContract):
    """The shared contract, run against the fake."""

    @pytest.fixture()
    def case(self):
        """The fake, with data on 1 Jan 2025 and none in February."""
        return SourceCase(
            provider=a_provider(),
            site=SITE,
            window=(datetime(2025, 1, 1, 0, 0), datetime(2025, 1, 1, 23, 0)),
            empty_window=(datetime(2025, 2, 1, 0, 0), datetime(2025, 2, 2, 0, 0)),
            unknown_site="No Such River at Nowhere",
            params={"SOE": {"measurement": "Field Baro Pressure (HRC)"}},
        )


class TestWhatTheFakeAddsBeyondTheContract:
    """Behaviour specific to the fake, which other tests rely on."""

    def test_extra_source_columns_pass_through(self):
        """A source's own columns arrive untouched."""
        result = a_provider().get_check_source(
            SITE, "INS", datetime(2025, 1, 1), datetime(2025, 1, 2)
        )
        assert list(result.data["Logger Baro"]) == [1008.5]

    def test_the_measurement_param_reaches_the_origin(self):
        """The origin names the measurement the run asked for."""
        result = a_provider().get_check_source(
            SITE,
            "SOE",
            datetime(2025, 1, 1),
            datetime(2025, 1, 2),
            {"measurement": "Field Baro Pressure (HRC)"},
        )
        assert result.metadata["origin"]["measurement"] == "Field Baro Pressure (HRC)"

    def test_calls_are_recorded(self):
        """A test can see what was asked."""
        provider = a_provider()
        provider.get_check_source(
            SITE, "INS", datetime(2025, 1, 1), datetime(2025, 1, 2)
        )
        assert provider.calls[-1][:3] == ("get_check_source", SITE, "INS")

    def test_a_provider_without_the_methods_is_not_a_check_source_provider(self):
        """Detection is by the methods being there, so older providers still work."""

        class Minimal:
            def close(self):
                pass

        assert not isinstance(Minimal(), SupportsCheckSources)


class SharedCacheProvider(FakeProvider):
    """A broken provider: hands out its cached frame instead of a copy."""

    def get_check_source(self, site, source, from_date, to_date, params=None):
        """Return the cached frame itself."""
        result = super().get_check_source(site, source, from_date, to_date, params)
        result.data = self.check_sources[source].data
        return result


class TestTheContractCatchesASharedCache:
    """The contract has teeth: a provider that shares its cache fails it."""

    def test_sharing_the_cache_fails_the_copy_rule(self):
        """Mutating a result must not change the next read."""
        provider = SharedCacheProvider(
            check_sources={
                "SOE": make_check_source([("2025-01-01 09:00", 1009.0, "")])
            },
            check_source_params={"SOE": {"measurement"}},
        )
        case = SourceCase(
            provider=provider,
            site=SITE,
            window=(datetime(2025, 1, 1), datetime(2025, 1, 2)),
            empty_window=(datetime(2025, 2, 1), datetime(2025, 2, 2)),
            unkwown_site="x",
            params={"SOE": {"measurement": "m"}},
        )
        with pytest.raises(AssertionError):
            CheckSourceContract().test_the_result_is_the_callers_to_change(case)
