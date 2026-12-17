"""Shared test helpers for anything that sits on top of a provider.

WHY THIS EXISTS
---------------
The Processor asks a *provider* for data. In tests we never want a server, so
we hand it a FakeProvider: an object with the same methods as the real thing,
returning data we chose, and remembering what it was asked.

Two rules, both learned the hard way (see ARCHITECTURE.md, "Testing approach"):

1.  The fake must be AS AWKWARD AS THE REAL PROVIDER. The first live runs
    found bugs that every test missed, because the fakes were kinder than the
    real thing. So:

    *   the data is built by running XML through whurl's REAL parser, so its
        shape (column name, index name, dtypes, NaN for blanks) cannot drift
        from what the provider really returns;
    *   an empty read looks exactly like the provider's: a DataFrame with no
        columns at all, and metadata holding only ``origin``;
    *   a provider that has been closed refuses further reads. The Processor
        does not own the provider (the orchestrator does) and must never
        close it.

2.  A method nobody has asked for yet is NOT silently stubbed. It raises, so a
    Processor that starts calling it unexpectedly fails loudly.
"""

from datetime import datetime, timedelta

import pandas as pd
from whurl.schemas.responses import GetDataResponse

from hydrobot.providers.types import (
    CheckData,
    CheckSourceData,
    DataProviderError,
    QualityData,
    SiteInfo,
    SourceNotSupportedError,
    StandardData,
)

SITE = "Manawatu at Teachers College"
MEASUREMENT = "Atmospheric Pressure"

# A real Hilltop response, cut down. {entries} is filled with one <E> per point.
# Dates are the "Calendar" kind (whurl converts them to datetimes for us).
_GET_DATA_XML = """<?xml version="1.0" ?>
<Hilltop>
    <Agency>Test Council</Agency>
    <Measurement SiteName="{site}">
        <DataSource Name="{measurement}" NumItems="1">
            <TSType>StdSeries</TSType>
            <DataType>SimpleTimeSeries</DataType>
            <Interpolation>Instant</Interpolation>
            <ItemInfo ItemNumber="1">
                <ItemName>{measurement}</ItemName>
                <ItemFormat>F</ItemFormat>
                <Divisor>{divisor}</Divisor>
                <Units>hPa</Units>
                <Format>####.#</Format>
            </ItemInfo>
        </DataSource>
        <Data DateFormat="Calendar" NumItems="1">
{entries}
        </Data>
    </Measurement>
</Hilltop>
"""


def make_origin(**overrides) -> dict:
    """An ``Origin`` as the real provider records it (see providers/types.py)."""
    origin = {
        "provider": "fake",
        "source_tag": "FAK",
        "base_url": "http://example.invalid",
        "hts": "RawLoggerNet.hts",
        "site": SITE,
        "measurement": MEASUREMENT,
        "ts_type": "StdSeries",
        "from_date": datetime(2025, 1, 1, 0, 0),
        "to_date": datetime(2025, 1, 1, 1, 0),
        "retrieved_at": datetime(2026, 1, 1, 12, 0),
        "request_url": "http://example.invalid/RawLoggerNet.hts?Service=Hilltop",
    }
    origin.update(overrides)
    return origin


def make_xml(
    values: list[float | None],
    *,
    start: str = "2025-01-01 00:00",
    step_minutes: int = 5,
    positions: list[int] | None = None,
    divisor: int = 1,
    measurement: str = MEASUREMENT,
) -> str:
    """Build the XML a Hilltop server would send for a standard series.

    ``values`` are the readings, one every ``step_minutes`` from ``start``.
    ``None`` is a blank value, which whurl turns into NaN.

    ``positions`` lets a test leave gaps: it gives the slot number of each
    value (default 0, 1, 2, ...), so ``values=[1, 2, 3]`` with
    ``positions=[0, 1, 3]`` has no reading in slot 2.

    ``values`` are the readings as written in the XML. If ``divisor`` is not 1,
    whurl divides them by it while parsing (so ``50.0`` with divisor 10 comes
    out as ``5.0``), exactly as it does for the real provider.
    """
    if positions is None:
        positions = list(range(len(values)))
    first = datetime.fromisoformat(start)

    entries = ""
    for position, value in zip(positions, values, strict=True):
        when = (first + timedelta(minutes=step_minutes * position)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )
        text = "" if value is None else repr(value)
        entries += f"           <E><T>{when}</T><I1>{text}</I1></E>\n"

    return _GET_DATA_XML.format(
        site=SITE, measurement=measurement, divisor=divisor, entries=entries
    )


def make_standard(
    values: list[float | None],
    *,
    origin: dict | None = None,
    **xml_options,
) -> StandardData:
    """Build a ``StandardData`` the way the real provider would return it.

    The readings are desribed exactly as ``make_xml`` (which takes the
    same options), then run through whurl's real parser. The metadata has the
    same keys the real provider builds in ``get_standard``; the divisor in it
    is for information only.
    """
    xml = make_xml(values, **xml_options)
    response = GetDataResponse.from_xml(xml)
    measurement_ = response.measurements[0]
    item = measurement_.data_source.item_info[0]

    metadata = {
        "item_name": item.item_name,
        "item_format": item.item_format,
        "divisor": 1 if item.divisor is None else item.divisor,
        "units": item.units,
        "number_format": item.format,
        "origin": (
            origin
            if origin is not None
            else make_origin(measurement=xml_options.get("measurement", MEASUREMENT))
        ),
    }
    return StandardData(data=measurement_.data.timeseries, metadata=metadata)


def empty_standard(origin: dict | None = None) -> StandardData:
    """What the real provider returns when the range holds no data.

    Note what is NOT here: no columns, no index, and none of the item
    metadata. Only the origin survives, because "we asked and got nothing" is
    worth knowing.
    """
    return StandardData(
        data=pd.DataFrame(),
        metadata={"origin": origin if origin is not None else make_origin()},
    )


# A real quality response, cut down. Note the values arrive as TEXT from whurl;
# the real provider turns them into integers, so make_quality does too.
_QUALITY_XML = """<?xml version="1.0" ?>
<Hilltop>
    <Agency>Test Council</Agency>
    <Measurement SiteName="{site}">
        <DataSource Name="{measurement}" NumItems="1">
            <TSType>StdQualSeries</TSType>
            <DataType>SimpleTimeSeries</DataType>
            <Interpolation>Event</Interpolation>
            <ItemInfo ItemNumber="1">
                <ItemName>{measurement}</ItemName>
                <ItemFormat>S</ItemFormat>
                <Divisor>1</Divisor>
                <Units></Units>
                <Format>$$$</Format>
            </ItemInfo>
        </DataSource>
        <Data DateFormat="Calendar" NumItems="1">
{entries}
        </Data>
    </Measurement>
</Hilltop>
"""

# A real check response, cut down. Look at the ItemInfo order: 1, 3, 2 (Comment
# before Recorder Time), as real responses have it, though the data columns come
# out in item-number order. See ARCHITECTURE.md section 7.
_CHECK_XML = """<?xml version="1.0" ?>
<Hilltop>
    <Agency>Test Council</Agency>
    <Measurement SiteName="{site}">
        <DataSource Name="{measurement}" NumItems="3">
            <TSType>CheckSeries</TSType>
            <DataType>SimpleTimeSeries</DataType>
            <Interpolation>Discrete</Interpolation>
            <ItemFormat>45</ItemFormat>
            <ItemInfo ItemNumber="1">
                <ItemName>{item}</ItemName>
                <ItemFormat>F</ItemFormat>
                <Divisor>1</Divisor>
                <Units>hPa</Units>
                <Format>####.#</Format>
            </ItemInfo>
            <ItemInfo ItemNumber="3">
                <ItemName>Comment</ItemName>
                <ItemFormat>S</ItemFormat>
                <Divisor>1</Divisor>
                <Units></Units>
                <Format>###</Format>
            </ItemInfo>
            <ItemInfo ItemNumber="2">
                <ItemName>Recorder Time</ItemName>
                <ItemFormat>D</ItemFormat>
                <Divisor>1</Divisor>
                <Units></Units>
                <Format>#.##</Format>
            </ItemInfo>
        </DataSource>
        <Data DateFormat="Calendar" NumItems="3">
{entries}
        </Data>
    </Measurement>
</Hilltop>
"""

CHECK_ITEM = "Check Pressure"
CHECK_MEASUREMENT = f"{CHECK_ITEM} [{MEASUREMENT}]"


def make_quality_xml(
    codes: list[int],
    *,
    start: str = "2025-01-01 00:00",
    step_minutes: int = 30,
) -> str:
    """Build the XML a Hilltop server would send for a quality series.

    ``codes`` are the quality codes, one every ``step_minutes`` from ``start``.
    """
    first = datetime.fromisoformat(start)
    entries = ""
    for position, code in enumerate(codes):
        when = (first + timedelta(minutes=step_minutes * position)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )
        entries += f"           <E><T>{when}</T><I1>{code}</I1></E>\n"
    return _QUALITY_XML.format(site=SITE, measurement=MEASUREMENT, entries=entries)


def make_quality(
    codes: list[int],
    *,
    origin: dict | None = None,
    **xml_options,
) -> QualityData:
    """Build a ``QualityData`` the way the real provider would return it.

    The readings are described as ``make_quality_xml`` (which takes the same
    options), then run through whurl's real parser, then the integer conversion
    the real ``get_quality`` does.
    """
    xml = make_quality_xml(codes, **xml_options)
    found = GetDataResponse.from_xml(xml).measurements[0]
    return QualityData(
        data=found.data.timeseries.astype(int),
        metadata={
            "origin": (
                origin if origin is not None else make_origin(ts_type="StdQualSeries")
            )
        },
    )


def empty_quality(origin: dict | None = None) -> QualityData:
    """What the real provider returns when there is no quality series."""
    return QualityData(
        data=pd.DataFrame(),
        metadata={
            "origin": (
                origin if origin is not None else make_origin(ts_type="StdQualSeries")
            )
        },
    )


def mowsecs(when: str) -> int:
    """Seconds since 1940-01-01: how Hilltop stores a date inside an item."""
    return int((datetime.fromisoformat(when) - datetime(1940, 1, 1)).total_seconds())


def make_check_xml(
    rows: list[tuple[str, float, str, str]],
    *,
    item: str = CHECK_ITEM,
    measurement: str = MEASUREMENT,
) -> str:
    """Build the XML a Hilltop server would send for a check series.

    Each row is ``(check_time, value, recorder_time, comment)``, with times
    written like ``"2025-01-01 09:00"``. A comment of ``""`` is a blank one.
    """
    entries = ""
    for check_time, value, recorder_time, comment in rows:
        when = datetime.fromisoformat(check_time).strftime("%Y-%m-%dT%H:%M:%S")
        entries += (
            f"          <E><T>{when}</T><I1>{value}</I1>"
            f"<I2>{mowsecs(recorder_time)}</I2><I3>{comment}</I3></E>\n"
        )
    return _CHECK_XML.format(
        site=SITE, measurement=measurement, item=item, entries=entries
    )


def make_check(
    rows: list[tuple[str, float, str, str]],
    *,
    origin: dict | None = None,
    **xml_options,
) -> CheckData:
    """Build a ``CheckData`` the way the real provider would return it.

    The rows are described as ``make_check_xml`` (which takes the same options),
    run through whurl's real parser, and the metadata is built the way the real
    ``get_check`` builds it (items sorted into COLUMN order).
    """
    xml = make_check_xml(rows, **xml_options)
    found = GetDataResponse.from_xml(xml).measurements[0]
    items = sorted(found.data_source.item_info, key=lambda i: i.item_number)
    return CheckData(
        data=found.data.timeseries,
        metadata={
            "item_format": found.data_source.item_format,
            "origin": (
                origin
                if origin is not None
                else make_origin(ts_type="CheckSeries", hts="HydrobotCheckData.hts")
            ),
            "items": [
                {
                    "item_name": i.item_name,
                    "item_format": i.item_format,
                    "divisor": 1 if i.divisor is None else i.divisor,
                    "units": i.units,
                    "number_format": i.format,
                }
                for i in items
            ],
        },
    )


def empty_check(origin: dict | None = None) -> CheckData:
    """What the real provider returns when there is no check data."""
    return CheckData(
        data=pd.DataFrame(),
        metadata={
            "origin": (
                origin
                if origin is not None
                else make_origin(ts_type="CheckSeries", hts="HydrobotCheckData.hts")
            )
        },
    )


def make_check_source(
    rows: list[tuple[str, float, str]],
    *,
    units: str = "hPa",
    **extra_columns: list,
) -> CheckSourceData:
    """Build a ``CheckSourceData`` the way a provider returns one.

    Each row is ``(time, value, comment)``, with times written like
    ``"2025-01-01 09:00"``. ``extra_columns`` adds source-specific columns, one
    list per column, a value for each row. The origin is added when it is read.
    """
    index = pd.DatetimeIndex([datetime.fromisoformat(r[0]) for r in rows], name="Time")
    frame = pd.DataFrame(
        {
            "Value": pd.Series([r[1] for r in rows], index=index, dtype="float64"),
            "Comment": pd.Series([r[2] for r in rows], index=index, dtype="object"),
        }
    )
    for name, values in extra_columns.items():
        frame[name] = values
    return CheckSourceData(data=frame, metadata={"units": units})


class FakeProvider:
    """A DataProvider with canned answers that records every call.

    ``calls`` holds one tuple per call, e.g.
    ``("get_standard", site, measurement, from_date, to_date)``, so a test can
    check what was ASKED, not only what came back.
    """

    def __init__(
        self,
        *,
        standard: StandardData | None = None,
        standard_error: Exception | None = None,
        standard_by_series: dict[tuple[str, str], StandardData] | None = None,
        quality: QualityData | None = None,
        quality_error: Exception | None = None,
        check: CheckData | None = None,
        check_error: Exception | None = None,
        check_sources: dict[str, CheckSourceData] | None = None,
        check_source_params: dict[str, set[str]] | None = None,
        sites: set[str] | None = None,
    ):
        self.standard = standard
        self.quality = quality
        self.check = check

        self.standard_error = standard_error
        self.quality_error = quality_error
        self.check_error = check_error
        # Answers for particular series, keyed by ``(site, measurement)``. A
        # series not listed here gets ``standard``. This is for the few things
        # that read a second series (companion or alternative sites).
        self.standard_by_series = standard_by_series or {}
        # Check sources by tag, and the params each accepts. Readings are cut to
        # the window asked for, as a real source would. ``sites`` lists the
        # sites that exist (None: any).
        self.check_sources = check_sources or {}
        self.check_source_params = check_source_params or {}
        self.sites = sites
        self.calls: list[tuple] = []
        self.closed = False

    # --- lifecycle: owned by whoever built the provider, never the Processor -

    def close(self):
        """Close the provider. After this, reads fail, as with the real one."""
        self.closed = True

    def __enter__(self):
        """Return the provider, so it can be used in a ``with`` block."""
        return self

    def __exit__(self, *exc):
        """Close the provider on leaving the ``with`` block."""
        self.close()

    def _check_open(self):
        if self.closed:
            raise DataProviderError("provider is closed")

    # --- the questions a Processor can ask ---

    def get_standard(self, site, measurement, from_date, to_date) -> StandardData:
        """Return the canned standard data, recording the question."""
        self._check_open()
        self.calls.append(("get_standard", site, measurement, from_date, to_date))
        if self.standard_error is not None:
            raise self.standard_error
        if (site, measurement) in self.standard_by_series:
            return self.standard_by_series[(site, measurement)]
        if self.standard is None:
            raise AssertionError("this test gave the FakeProvider no standard data")
        return self.standard

    def get_quality(self, site, measurement, from_date, to_date) -> QualityData:
        """Return the canned quality data, recording the question."""
        self._check_open()
        self.calls.append(("get_quality", site, measurement, from_date, to_date))
        if self.quality_error is not None:
            raise self.quality_error
        if self.quality is None:
            raise AssertionError("this test gave the FakeProvider no quality data")
        return self.quality

    def get_check(self, site, measurement, from_date, to_date) -> CheckData:
        """Return the canned check data, recording the question."""
        self._check_open()
        self.calls.append(("get_check", site, measurement, from_date, to_date))
        if self.check_error is not None:
            raise self.check_error
        if self.check is None:
            raise AssertionError("this test gave the FakeProvider no check data")
        return self.check

    def check_source_tags(self) -> frozenset[str]:
        """Return the tags of the canned check sources."""
        return frozenset(self.check_sources)

    def get_check_source(
        self, site, source, from_date, to_date, params=None
    ) -> CheckSourceData:
        """Returned the canned readings of a check source, cut to the window."""
        self._check_open()
        self.calls.append(
            ("get_check_source", site, source, from_date, to_date, dict(params or {}))
        )
        if source not in self.check_sources:
            raise SourceNotSupportedError(
                f"No check source {source!r}. Available: {sorted(self.check_sources)}"
            )
        unknown = set(params or {}) - self.check_source_params.get(source, set())
        if unknown:
            raise ValueError(
                f"Check source {source!r} has no parameter {sorted(unknown)}"
            )
        if self.sites is not None and site not in self.sites:
            raise DataProviderError(f"No site {site!r}")
        canned = self.check_sources[source]
        window = (canned.data.index >= from_date) & (canned.data.index <= to_date)
        return CheckSourceData(
            data=canned.data[window].copy(),
            metadata={
                **canned.metadata,
                "origin": make_origin(
                    source_tag=source,
                    site=site,
                    measurement=(params or {}).get("measurement", ""),
                    ts_type="CheckSource",
                    from_date=from_date,
                    to_date=to_date,
                ),
            },
        )

    def last_processed_time(self, site, measurement) -> datetime | None:
        """Fail loudly: only resolve() asks this, not the Processor."""
        raise NotImplementedError("only resolve() asks this, not the Processor")

    def get_site_info(self, site) -> SiteInfo:
        """Fail loudly: only resolve() asks this, not the Processor."""
        raise NotImplementedError("only resolve() asks this, not the Processor")


def make_run_config(**overrides) -> dict:
    """A complete run config, as ``resolve()`` would produce it.

    Only the keys the Processor reads. Real run configs carry many more (the
    Processor ignores them), and overrides can add or replace any key.
    """
    config = {
        "site": SITE,
        "standard_measurement_name": MEASUREMENT,
        "data_family": "atmospheric_pressure",
        "from_date": "2025-01-01 00:00",
        "to_date": "2025-01-01 01:00",
    }
    config.update(overrides)
    return config
