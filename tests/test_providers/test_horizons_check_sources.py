"""Check sources on the Horizons provider.

HOW THESE TESTS WORK
--------------------
Two kinds of test live here.

1. The SHARED CONTRACT (``TestHorizonsCheckSources``). Every provider has to
   pass these rules, whoever wrote it. Nothing to write here: we only say how
   to reach Horizons and what it holds (the ``case`` fixture).
2. Tests of what is specific to HORIZONS (further down): which HTS file each
   tag is read from, how the columns are reshaped, what Horizons refuses.

Neither talks to a server. ``WindowedCheckClient`` is a pretend check HTS: it
holds a few series and answers like Hilltop does, including its odd habit of
reporting "nothing" as an ERROR document (see ``HilltopError`` in horizons.py).
"""

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest
from whurl.exceptions import HilltopResponseError

from hydrobot.providers import horizons as horizons_module
from hydrobot.providers.horizons import HorizonsProvider
from hydrobot.providers.protocol import SupportsCheckSources
from hydrobot.providers.types import DataProviderError
from tests.provider_contract import CheckSourceContract, SourceCase

SITE = "Manawatu at Teachers College"
UNKNOWN_SITE = "Manawatu at Nowhere"
HTP_NAME = "Check Pressure [Atmospheric Pressure]"
SOE_NAME = "Field Baro Pressure (HRC)"
START, END = datetime(2025, 1, 1), datetime(2025, 1, 1, 23, 0)
NOW = datetime(2026, 10, 19, 9, 30)


def hilltop_error(message: str) -> HilltopResponseError:
    """An error document, worded the way a real Horizons server words it."""
    return HilltopResponseError(f"Parse Error: Hilltop GetData error: {message}")


class FakeGetDataRequest:
    """Stands in for whurl's GetDataRequest.

    The provider only uses the real one to work out the URL of a request that
    came back empty.
    """

    def __init__(self, **kwargs):
        """Accept whatever the provider builds a request with."""

    def gen_url(self):
        """Return a fixed URL."""
        return "http://example.invalid/hilltop/HydrobotCheckData.hts?fake"


@pytest.fixture(autouse=True)
def _fake_request_class(monkeypatch):
    """Use the fake request class in every test in this file."""
    monkeypatch.setattr(horizons_module, "GetDataRequest", FakeGetDataRequest)


class ClosableFake:
    """Like a real client: once closed, it refuses to answer."""

    closed = False

    def close(self):
        """Close for good."""
        self.closed = True

    def _check_open(self):
        """Refuse to answer once closed."""
        if self.closed:
            raise RuntimeError("Cannot send a request, as the client has been closed.")


def htp_series(rows=None):
    """A CheckSeries, shaped as whurl parses one: three items, typed columns."""
    rows = rows or [
        ("2025-01-01 09:00", 1009.0, "2025-01-01 09:02", "ok"),
        ("2025-01-01 10:00", 1010.5, "2025-01-01 10:01", ""),
    ]
    index = pd.DatetimeIndex([r[0] for r in rows], name="DateTime")
    frame = pd.DataFrame(
        {
            "Check Pressure": [r[1] for r in rows],
            "Recorder Time": pd.to_datetime([r[2] for r in rows]),
            "Comment": [r[3] for r in rows],
        },
        index=index,
    )
    items = [
        ("Check Pressure", "F", "hPa", "####.#"),
        ("Recorder Time", "D", "", "#.##"),
        ("Comment", "S", "", "###"),
    ]
    return SimpleNamespace(
        data_source=SimpleNamespace(
            name="Atmospheric Pressure",
            ts_type="CheckSeries",
            item_format="45",
            item_info=[
                SimpleNamespace(
                    item_number=number,
                    item_name=name,
                    item_format=kind,
                    divisor=None,
                    units=units,
                    format=number_format,
                )
                for number, (name, kind, units, number_format) in enumerate(items, 1)
            ],
        ),
        data=SimpleNamespace(timeseries=frame),
    )


def soe_series(extra_column=False):
    """A StdSeries (one value column), as Hilltop keeps SoE measurements."""
    index = pd.DatetimeIndex(["2025-01-01 09:00", "2025-01-01 10:00"], name="DateTime")
    frame = pd.DataFrame({"Field Baro Pressure": [1008.0, 1011.0]}, index=index)
    if extra_column:
        frame["Quality"] = ["600", "600"]
    return SimpleNamespace(
        data_source=SimpleNamespace(
            name=SOE_NAME,
            ts_type="StdSeries",
            item_info=[SimpleNamespace(units="hPa")],
        ),
        data=SimpleNamespace(timeseries=frame),
    )


class WindowedCheckClient(ClosableFake):
    """A pretend check HTS, answering the way Hilltop does.

    ``series`` maps ``(site, measurement, ts_type)`` to a measurement. Asking
    for a site it has never heard of, or a series it doesn't hold, or a range
    with nothing in it, raises Hilltop's error for that; otherwise you get the
    series cut to the range asked for. Every call is kept in ``calls``.
    """

    base_url = "http://example.invalid/hilltop"
    hts_endpoint = "HydrobotCheckData.hts"

    def __init__(self, series):
        self.series = series
        self.calls = []

    def get_data(self, **kwargs):
        """Answer a GetData request the way Hilltop would."""
        self._check_open()
        self.calls.append(kwargs)
        site, measurement = kwargs["site"], kwargs["measurement"]
        if site not in {key[0] for key in self.series}:
            raise hilltop_error(f"No data for site {site}")
        found = self.series.get((site, measurement, kwargs["ts_type"]))
        if found is None:
            raise hilltop_error(f"No Data Source for {measurement} at this site.")

        frame = found.data.timeseries
        cut = frame.loc[kwargs["from_datetime"] : kwargs["to_datetime"]].copy()
        if cut.empty:
            raise hilltop_error("No data from 01-Feb-2025 00:00:00 to 02-Feb-2025")
        measurement_in_range = SimpleNamespace(
            data_source=found.data_source, data=SimpleNamespace(timeseries=cut)
        )
        return SimpleNamespace(
            measurements=[measurement_in_range],
            request=SimpleNamespace(gen_url=lambda: "http://example.invalid/request"),
        )


def a_provider(overrides: dict | None = None) -> HorizonsProvider:
    """A HorizonsProvider over a pretend check HTS holding one HTP and one SOE series.

    ``overrides`` replaces or adds series, keyed ``(site, measurement, ts_type)``.
    ``object.__new__`` skips ``__init__``, so no real clients are built; only
    the attributes the check source reads use are set.
    """
    series: dict[Any, Any] = {
        (SITE, HTP_NAME, "CheckSeries"): htp_series(),
        (SITE, SOE_NAME, "StdSeries"): soe_series(),
    }
    series.update(overrides or {})
    provider: Any = object.__new__(HorizonsProvider)
    provider.client = ClosableFake()
    provider.check_client = WindowedCheckClient(series)
    provider.archive_client = None
    provider._clock = lambda: NOW  # noqa: SLF001
    return provider


class TestHorizonsCheckSources(CheckSourceContract):
    """The shared contract, run against the Horizons provider."""

    @pytest.fixture()
    def case(self):
        """Horizons with data on 1 Jan 2025 and none in February."""
        return SourceCase(
            provider=a_provider(),
            site=SITE,
            window=(START, END),
            empty_window=(datetime(2025, 2, 1), datetime(2025, 2, 2)),
            unknown_site=UNKNOWN_SITE,
            params={
                "HTP": {"measurement": HTP_NAME},
                "SOE": {"measurement": SOE_NAME},
            },
        )


# --- what is specific to Horizons --------------------------------------------


class TestHorizonsSpecifics:
    """Things the shared contract can't know: Horizons' own arrangements."""

    def test_the_tags_and_the_capability(self):
        """HTP and SOE are advertised, and hydrobot can detect the capability."""
        provider = a_provider()
        assert provider.check_source_tags() == frozenset({"HTP", "SOE"})
        assert isinstance(provider, SupportsCheckSources)

    def test_htp_asks_the_check_hts_for_a_check_series(self):
        """HTP is a CheckSeries, and nothing is sent to the standard client."""
        provider = a_provider()
        provider.get_check_source(SITE, "HTP", START, END, {"measurement": HTP_NAME})
        call = provider.check_client.calls[0]
        assert call["ts_type"] == "CheckSeries"
        assert call["measurement"] == HTP_NAME

    def test_htp_calls_the_check_item_value_and_keeps_the_other_items(self):
        """The check item becomes ``Value``; Recorder Time and Comment stay."""
        result = a_provider().get_check_source(
            SITE, "HTP", START, END, {"measurement": HTP_NAME}
        )
        assert list(result.data.columns) == ["Value", "Recorder Time", "Comment"]
        assert result.data["Value"].iloc[0] == 1009.0
        assert result.metadata["units"] == "hPa"

    def test_soe_asks_the_check_hts_for_a_standard_series(self):
        """SOE is a StdSeries held in the CHECK file, and its origin says so."""
        provider = a_provider()
        result = provider.get_check_source(
            SITE, "SOE", START, END, {"measurement": SOE_NAME}
        )
        assert provider.check_client.calls[0]["ts_type"] == "StdSeries"
        origin = result.metadata["origin"]
        assert origin["source_tag"] == "SOE"
        assert origin["ts_type"] == "StdSeries"
        assert origin["hts"] == "HydrobotCheckData.hts"

    def test_soe_with_more_than_one_columns_is_an_error(self):
        """Only one value column is understood; it says what it found instead."""
        provider = a_provider({(SITE, SOE_NAME, "StdSeries"): soe_series(True)})
        with pytest.raises(DataProviderError, match="single value column"):
            provider.get_check_source(
                SITE, "SOE", START, END, {"measurement": SOE_NAME}
            )

    def test_a_missing_measurement_is_a_value_error(self):
        """Both sources need to be told which series to read."""
        for tag in ("HTP", "SOE"):
            with pytest.raises(ValueError, match="needs a 'measurement'"):
                a_provider().get_check_source(SITE, tag, START, END, {})

    def test_an_htp_series_without_the_check_item_is_an_error(self):
        """A series of the right name but the wrong items is a wrong name."""
        wrong = htp_series()
        wrong.data.timeseries = wrong.data.timeseries.rename(
            columns={"Check Pressure": "Other"}
        )
        provider = a_provider({(SITE, HTP_NAME, "CheckSeries"): wrong})
        with pytest.raises(DataProviderError, match="no item 'Check Pressure'"):
            provider.get_check_source(
                SITE, "HTP", START, END, {"measurement": HTP_NAME}
            )
