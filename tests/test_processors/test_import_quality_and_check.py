"""Tests for reading quality and check ata into a Processor.

HOW THESE TESTS WORK
--------------------
They follow ``test_import_standard.py``. There are three methods:

*   ``import_quality(...)`` and ``import_check(...)`` READ a series from the
    provider and RETURN it as a frame. They store nothing, so they can be used
    for other series too (``rf_processor``) reads its historic check data this
    way).
*   ``load_data()`` reads the run's OWN series and STORES them, with what the
    provider said about them (the check item descriptions the XML export needs).

The provider is a FakeProvider (see tests/fake_provider.py). It records what it
was asked, so these tests check the question as well as the answer.
"""
from pandas.tests.util.test_deprecate_nonkeyword_arguments import i

from datetime import datetime

import pandas as pd
import pytest

from hydrobot.processors.frames import EMPTY_CHECK_DATA, EMPTY_QUALITY_DATA
from hydrobot.processors.processor import Processor
from hydrobot.providers.types import DataProviderError
from tests.fake_provider import (
    CHECK_ITEM,
    CHECK_MEASUREMENT,
    MEASUREMENT,
    SITE,
    FakeProvider,
    empty_check,
    empty_quality,
    empty_standard,
    make_check,
    make_origin,
    make_quality,
    make_run_config,
    make_standard,
)

ROWS = [
    ("2025-01-01 00:20", 1009.0, "2025-01-01 00:21", "first check"),
    ("2025-01-01 00:50", 1010.5, "2025-01-01 00:51", ""),
]
START = datetime(2025, 1, 1, 0, 0)
END=datetime(2025, 1, 1, 1, 0)

def build(*, check_measurement=CHECK_MEASUREMENT, **provider_options):
    """Return ``(processor, provider)`` for a run with a check measurement."""
    provider = FakeProvider(**provider_options)
    config = make_run_config(check_measurement_name=check_measurement)
    return Processor(config, provider), provider


def issues_with(processor, code):
    """Return the processing issues that have this code."""
    frame = processor.processing_issues
    return frame[frame["code"] == code]


class TestImportQuality:
    """Importing quality."""

    def test_the_provider_is_asked_for_the_standard_measurements_quality(self):
        """The provider is asked for the standard measurement's quality."""
        processor, provider = build(quality=make_quality([600]))

        processor.import_quality()

        assert provider.calls == [("get_quality", SITE, MEASUREMENT, START, END)]

    def test_the_dates_passed_are_real_datetimes(self):
        """The dates passed are real datetimes."""
        processor, provider = build(quality=make_quality([600]))

        processor.import_quality()

        _, _, _, from_date, to_date = provider.calls[0]
        assert isinstance(from_date, datetime)
        assert isinstance(to_date, datetime)

    def test_the_arguments_can_ask_for_something_else(self):
        """The arguments can ask for something else."""
        processor, provider = build(quality=make_quality([600]))

        processor.import_quality(
            site="Another Site",
            measurement="Water Temperature",
            from_date="2024-06-01 00:00",
            to_date="2024-06-02 00:00",
        )

        assert provider.calls == [
            (
                "get_quality",
                "Another Site",
                "Water Temperature",
                datetime(2024, 6, 1),
                datetime(2024, 6, 2),
            )
        ]

    def test_it_returns_the_quality_frame(self):
        """It returns the quality frame."""
        processor, _ = build(quality=make_quality([600, 500]))

        frame = processor.import_quality()

        assert list(frame["Raw"]) == [600, 500]
        assert list(frame["Value"]) == [600, 500]

    def test_it_stores_nothing(self):
        """It stores nothing."""
        processor, _ = build(quality=make_quality([600, 500]))

        processor.import_quality()

        assert processor.quality_data.empty

    def test_no_quality_is_an_empty_frame_and_a_reported_error(self):
        """No quality is an empty frame and a reported error."""
        processor, _ = build(quality=empty_quality())

        frame = processor.import_quality()

        assert frame.empty
        assert list(frame.columns) == list(EMPTY_QUALITY_DATA.columns)
        (issue,) = issues_with(processor, "MQD").itertuples()
        assert issue.message_type == "error"
        assert issue.series_type == "Quality"

    def test_a_provider_error_reaches_the_caller(self):
        """A provider error reaches the caller."""
        processor, _ = build(quality_error=DataProviderError("two series"))

        with pytest.raises(DataProviderError, match="two series"):
            processor.import_quality()

class TestImportCheck:
    """Importing check data."""

    def test_the_provider_is_asked_for_the_runs_check_measurement(self):
        """The provider is asked for the run's check measurement."""
        processor, provider = build(check=make_check(ROWS))

        processor.import_check()

        assert provider.calls == [("get_check", SITE, CHECK_MEASUREMENT, START, END)]

    def test_the_arguments_can_ask_for_something_else(self):
        """The arguments can ask for something else."""
        other = make_check(ROWS, item="Check Temp")
        processor, provider = build(check=other)

        processor.import_check(
            site="Another Site",
            measurement="Check Temp [Water Temperature]",
            from_date="2024-06-01 00:00",
            to_date="2024-06-02 00:00",
        )

        assert provider.calls == [
            (
                "get_check",
                "Another Site",
                "Check Temp [Water Temperature]",
                datetime(2024, 6, 1),
                datetime(2024, 6, 2),
            )
        ]

    def test_the_check_item_is_named_by_the_measurement_asked_for(self):
        # No check_measurement_name in the run, and none needed: the caller names
        # the measurement, and the check value is the item in from of "[".
        """The check item is named by the measurement asked for."""
        provider = FakeProvider(check=make_check(ROWS, item="Check Temp"))
        processor = Processor(make_run_config(), provider)

        frame = processor.import_check(measurement="Check Temp [Water Temperature]")

        assert list(frame["Raw"]) == [1009.0, 1010.5]

    def test_it_returns_the_check_frame(self):
        """It returns the check frame."""
        processor, _ = build(check=make_check(ROWS))

        frame = processor.import_check()

        assert list(frame["Raw"]) == [1009.0, 1010.5]
        assert list(frame["Recorder Time"]) == [
            pd.Timestamp("2025-01-01 00:21"),
            pd.Timestamp("2025-01-01 00:51"),
        ]

    def test_source_comes_from_the_providers_origin(self):
        """Source comes from the provider's origin."""
        check = make_check(ROWS, origin=make_origin(source_tag="ZZZ"))
        processor, _ = build(check=check)

        frame = processor.import_check()

        assert set(frame["Source"]) == {"ZZZ"}

    def test_it_stores_nothing(self):
        """It stores nothing."""
        processor, _ = build(check=make_check(ROWS))
        before = processor.check_item_info.copy()

        processor.import_check()

        assert processor.check_data.empty
        assert processor.check_item_info == before
        assert processor._check_data_format_titles == []  # noqa: SLF001

    def test_no_check_data_is_an_empty_frame_and_a_reported_error(self):
        """No check data is an empty frame and a reported error."""
        processor, _ = build(check=empty_check())

        frame = processor.import_check()

        assert frame.empty
        assert list(frame.columns) == list(EMPTY_CHECK_DATA.columns)
        (issue,) = issues_with(processor, "MCD").itertuples()
        assert issue.message_type == "error"

    def test_an_implausible_recorder_time_is_reported_and_kept(self):
        """An implausible recorder time is reported and kept."""
        rows = [("2025-01-01 00:20", 1009.0, "1957-10-14 14:34", "")]
        processor, _ = build(check=make_check(rows))

        frame = processor.import_check()

        (issue,) = issues_with(processor, "RTM").itertuples()
        assert issue.message_type == "warning"
        assert frame["Recorder Time"].iloc[0] == pd.Timestamp("1957-10-14 14:34")

    def test_a_run_with_no_check_measurement_cannot_read_check_data(self):
        # There is no fallback to another name: asking for check data without
        # saying which, is a mistake worth stopping for.
        """A run with no check measurement cannot read check data."""
        provider = FakeProvider(check=make_check(ROWS))
        processor = Processor(make_run_config(), provider)

        with pytest.raises(ValueError, match="check_measurement_name"):
            processor.import_check()

        assert provider.calls == []

    def test_a_provider_error_reaches_the_caller(self):
        """A provider error reaches the caller."""
        processor, _ = build(check_error=DataProviderError("two series"))

        with pytest.raises(DataProviderError, match="two series"):
            processor.import_check()


class TestLoadData:
    """Loading the run's own data."""

    def test_check_data_is_stored_with_its_descriptions(self):
        """Check data is stored with its descriptions."""
        processor, _ = build(
            standard=make_standard([1000.0, 1001.0, 1002.0]), check=make_check(ROWS)
        )

        processor.load_data()

        assert list(processor.check_data["Raw"]) == [1009.0, 1010.5]
        assert processor.check_item_info == {
            "item_name": CHECK_ITEM,
            "item_format": "F",
            "divisor": 1,
            "units": "hPa",
            "number_format": "####.#",
        }
        assert processor._check_data_format_titles == [  # noqa: SLF001
            CHECK_ITEM,
            "Recorder Time",
            "Comment",
        ]
        assert processor.check_data_source_info["item_format"] == "45"

    def test_the_check_origin_is_recorded(self):
        """The check origin is recorded."""
        origin = make_origin(ts_type="CheckSeries", source_tag="CHK")
        processor, _ = build(
            standard=make_standard([1000.0, 1001.0, 1002.0]),
            check=make_check(ROWS, origin=origin),
        )

        processor.load_data()

        assert processor.check_origin == origin

    def test_a_run_with_no_check_measurement_reads_no_check_data(self):
        """A run with no check measurement reads no check data."""
        provider = FakeProvider(standard=make_standard([1000.0, 1001.0, 1002.0]))
        processor = Processor(make_run_config(), provider)

        processor.load_data()

        assert[call[0] for call in provider.calls] == ["get_standard"]
        assert processor.check_data.empty

    def test_check_can_be_switched_off(self):
        """Check can be switched off."""
        processor, provider = build(standard=make_standard([1000.0, 1001.0, 1002.0]))

        processor.load_data(check=False)

        assert [call[0] for call in provider.calls] == ["get_standard"]

    def test_quality_is_not_read_unless_asked_for(self):
        """Quality is not read unless asked for."""
        processor, provider = build(
            standard=make_standard([1000.0, 1001.0, 1002.0]), check=make_check(ROWS)
        )

        processor.load_data()

        assert "get_quality" not in [call[0] for call in provider.calls]
        assert processor.quality_data.empty

    def test_quailty_is_stored_when_asked_for(self):
        """Quality is stored when asked for."""
        origin = make_origin(ts_type="StdQualSeries", source_tag="QQQ")
        processor, _ = build(
            standard=make_standard([1000.0, 1001.0, 1002.0]),
            check=make_check(ROWS),
            quality=make_quality([600, 500], origin=origin),
        )

        processor.load_data(quality=True)

        assert list(processor.quality_data["Raw"]) == [600, 500]
        assert processor.quality_origin == origin

    def test_no_check_data_leaves_the_check_descriptions_alone(self):
        """No check data leaves the check descriptions alone."""
        processor, _ = build(
            standard=make_standard([1000.0, 1001.0, 1002.0]), check=empty_check()
        )
        before = processor.check_item_info.copy()

        processor.load_data()

        assert processor.check_data.empty
        assert processor.check_item_info == before
        assert processor._check_data_format_titels == []  # noqa: SLF001
        assert len(issues_with(processor, "MCD")) == 1

    def test_if_check_fails_nothing_is_stored(self):
        """If check fails nothing is stored."""
        processor, _ = build(
            standard=make_standard([1000.0, 1001.0, 1002.0]),
            check_error=DataProviderError("boom"),
        )

        with pytest.raises(DataProviderError):
            processor.load_data()

        assert processor.standard_data.empty
        assert processor.standard_origin is None

    def test_if_quality_fails_nothing_is_stored(self):
        processor, _ = build(
            standard=make_standard([1000.0, 1001.0, 1002.0]),
            check=make_check(ROWS),
            quality_error=DataProviderError("boom"),
        )

        with pytest.raises(DataProviderError):
            processor.load_data(quality=True)

        assert processor.standard_data.empty
        assert processor.check_data.empty

    def test_an_empty_standard_range_still_loads_the_check_data(self):
        """An empty standard range still loads the check data."""
        processor, _ = build(standard=empty_standard(), check=make_check(ROWS))

        processor.load_data()

        assert processor.standard_data.empty
        assert list(processor.check_data["Raw"]) == [1009.0, 1010.5]

    def test_the_provider_is_left_open(self):
        """The provider is left open."""
        processor, provider = build(
            standard=make_standard([1000.0, 1001.0, 1002.0]), check=make_check(ROWS)
        )

        processor.load_data()

        assert not provider.closed




