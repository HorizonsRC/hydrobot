"""Turn what a provider returns into the frames a Processor works on.

This is the PURE half of importing data: a provider's answer goes in, a frame
and a list of things worth reporting come out. Nothing here talks to a
server, a file or the Processor, so every rule can be tested with a small
table and no fakes.

The other half, asking the provider, lives on the Processor.
"""

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from hydrobot import utils
from hydrobot.processors.frames import (
    EMPTY_CHECK_DATA,
    EMPTY_QUALITY_DATA,
    EMPTY_STANDARD_DATA,
)
from hydrobot.providers.types import CheckData, QualityData, StandardData

# Codes for the processing issues raised while importing. They are kept as
# they were in the old Processor so that existing issue reports read
# the same.
NO_DATA_CODE = "MSD"
NO_QUALITY_CODE = "MQD"
NO_CHECK_CODE = "MCD"
FREQUENCY_CODE = "IRR"
# New: a check's "Recorder Time" is far from the time the check was recorded.
RECORDER_TIME_CODE = "RTM"

# How far a check's Recorder Time may be from the check's own time before it is
# reported. Recorder Time is the logger's clock at the check, so a few hours of
# drift is plausible. Real data has been found 65 years out (1957). A day is
# deliberately loose: the aim is to catch nonsense, not clock drift.
RECORDER_TIME_TOLERANCE = pd.Timedelta(days=1)


@dataclass(frozen=True)
class Note:
    """Something worth reporting as a processing issue.

    Importing does not report issues itself (it has no Processor to report
    to). It returns notes, and the Processor turns each into an issue. The
    fields are exactly the arguments of ``Processor.report_processing_issue``.
    """

    comment: str
    message_type: str  # "info", "warning" or "error"
    code: str | None = None
    series_type: str | None = None
    start_time: object = None
    end_time: object = None


@dataclass(frozen=True)
class StandardFrame:
    """A standard series ready to process, plus what happened building it."""

    data: pd.DataFrame
    # What the data was regularised to. None of it is empty or irregular.
    frequency: str | None
    notes: list[Note] = field(default_factory=list)


def standard_frame(
    standard: StandardData,
    *,
    measurement: str,
    frequency: str | None,
    infer_frequency: bool,
) -> StandardFrame:
    """Build the standard frame (``Raw``, ``Value``, ...) from a provider read.

    The provider has already scaled and typed the values, so nothing is
    divided or converted here. Only the first column is used. A standard
    series has one item, and the provider says so.

    Frequency, in order of preference:

    1.  ``frequency`` is given: the data is regularised to it, with NaN where
        points are missing.
    2.  Otherwise, if ``infer_frequency``: the most common gap between points
        is used. If there are too few points to tell (fewer than three), the
        data is left as it is and a warning says so.
    3.  Otherwise the data is irregular (rainfall, say) and left alone.

    Parameters
    ----------
    standard : StandardData
        What ``provider.get_standard`` returned. An empty read is normal and
        gives an empty frame plus an error note; it is the caller's job to
        decide what that means for the run.
    measurement : str
        The measurement that was asked for. Only used in messages.
    frequency : str or None
        A pandas frequency string such as ``"5min"``.
    infer_frequency : bool
        Whether to work out the frequency when none is given.
    """
    if standard.data.empty:
        origin = standard.metadata.get("origin", {})
        # Only an empty RANGE arrives here as "no data": the provider raises for
        # a site or measurement the server does not know. It is still reported
        # as an error, since a run that expected data found none, and the URL
        # lets an analyst paste it into a browser and see what the server said.
        where = origin.get("request_url", "unknown request")
        note = Note(
            comment=(
                f"No standard data found within specified date range. "
                f"Request: {where}"
            ),
            message_type="error",
            code=NO_DATA_CODE,
            series_type="Standard",
            start_time=origin.get("from_date"),
            end_time=origin.get("to_date"),
        )
        return StandardFrame(EMPTY_STANDARD_DATA.copy(), None, [note])

    values = standard.data.iloc[:, [0]]
    notes: list[Note] = []

    if frequency is not None:
        used = frequency
    elif infer_frequency and len(values) >= 3:
        used = utils.infer_frequency(values.index, method="mode")
        notes.append(Note(f"frequency inferred as {used}", "info", FREQUENCY_CODE))
    elif infer_frequency:
        used = None
        notes.append(
            Note(
                f"Only {len(values)} point(s) for {measurement}: too few to infer "
                "a frequency (needs 3). Left as it is.",
                "warning",
                FREQUENCY_CODE,
            )
        )
    else:
        used = None
        notes.append(
            Note(
                "No frequency provided and infer_frequency is set to False. "
                f"Assuming irregular data for {measurement}.",
                "info",
                FREQUENCY_CODE,
            )
        )

    if used is not None:
        values = values.asfreq(used, fill_value=np.nan)

    # Build the frame the same way the old Processor did, so that its shape
    # (columns, dtypes, the index called "Time") is exactly what the rest of
    # the processor expects.
    frame = EMPTY_STANDARD_DATA.copy()
    frame["Raw"] = values.iloc[:, 0]
    frame["Value"] = frame["Raw"]
    return StandardFrame(frame, used, notes)


@dataclass(frozen=True)
class QualityFrame:
    """A quality series ready to process, plus what happened building it."""

    data: pd.DataFrame
    notes: list[Note] = field(default_factory=list)


def quality_frame(quality: QualityData) -> QualityFrame:
    """Build the quality frame (``Raw``, ``Value``, ...) from a provider read.

    The provider hands over one column of integer quality codes. ``Raw`` is
    what the server held and ``Value`` starts out equal to it.

    An empty read is normal (nothing has been processed yet) and gives an empty
    frame. It is still reported, as it always has been, so the analyst can see
    that no existing quality was found. The request URL is included so they can
    paste it into a browser.

    Parameters
    ----------
    quality : QualityData
        What ``provider.get_quality`` returned.
    """
    if quality.data.empty:
        origin = quality.metadata.get("origin", {})
        note = Note(
            comment=(
                "No quality data found within specified date range. "
                f"Request: {origin.get('request_url', 'unknown request')}"
            ),
            message_type="error",
            code=NO_QUALITY_CODE,
            series_type="Quality",
            start_time=origin.get("from_date"),
            end_time=origin.get("to_date"),
        )
        return QualityFrame(EMPTY_QUALITY_DATA.copy(), [note])

    frame = EMPTY_QUALITY_DATA.copy()
    frame["Raw"] = quality.data.iloc[:, 0]
    frame["Value"] = frame["Raw"]
    return QualityFrame(frame)


@dataclass(frozen=True)
class CheckFrame:
    """A check series ready to process, plus what the provider said about it."""

    data: pd.DataFrame
    # The check item's own ItemInfo (item_name, item_format, divisor, units,
    # number_format). None if there was no data, so there is nothing to describe.
    item_info: dict | None = None
    # The names of ALL the items, in column order. The XML export needs these to
    # tell a 3-item check series from a 4-item one.
    item_names: list[str] = field(default_factory=list)
    # The data source's own item format, e.g. "45".
    item_format: str | None = None
    notes: list[Note] = field(default_factory=list)


def check_frame(check: CheckData, *, item_name: str) -> CheckFrame:
    """Build the check frame from a provider read.

    The provider has typed and scaled every column and named it by item, so
    columns are picked BY NAME and nothing is converted. (The old Processor
    converted here, a second time, and paired items with columns by position.)

    ``Source`` is the provider's own ``source_tag`` (it used to be hard-coded
    as ``"HTP"``). ``QC`` starts out True for every check.

    ``Recorder Time`` is passed through untouched. A record whose Recorder Time
    is more than ``RECORDER_TIME_TOLERANCE`` from its own time gets a warning
    note, since live data has been found a long way out. The value is not
    changed.

    An empty read gives an empty frame and an error note, as for the other series.

    Parameters
    ----------
    check : CheckData
        What ``provider.get_check`` returned.
    item_name : str
        The column holding the check value, e.g. ``"Check Pressure"``.

    Raises
    ------
    ValueError
        If data came back but has no column called ``item_name``, ``Recorder
        Time`` or ``Comment``. The run config names the check measurement
        exactly, so a column that isn't there means the configuration and the
        server disagree, and guessing another column risks processing the wrong
        numbers.
    """
    origin = check.metadata.get("origin", {})
    if check.data.empty:
        note = Note(
            comment=(
                "No check data found within specified date range. "
                f"Request: {origin.get('request_url', 'unknown request')}"
            ),
            message_type="error",
            code=NO_CHECK_CODE,
            series_type="CheckSeries",
            start_time=origin.get("from_date"),
            end_time=origin.get("to_date"),
        )
        return CheckFrame(EMPTY_CHECK_DATA.copy(), notes=[note])

    wanted = [item_name, "Recorder Time", "Comment"]
    missing = [name for name in wanted if name not in check.data.columns]
    if missing:
        raise ValueError(
            f"The check data has no column(s) {missing}. It has "
            f"{list(check.data.columns)}. Request: "
            f"{origin.get('request_url', 'unknown request')}"
        )

    items = check.metadata["items"]
    item_info = dict(next(item for item in items if item["item_name"] == item_name))

    frame = EMPTY_CHECK_DATA.copy()
    frame["Raw"] = check.data[item_name]
    frame["Value"] = frame["Raw"]
    frame["Recorder Time"] = check.data["Recorder Time"]
    frame["Comment"] = check.data["Comment"]
    frame["Source"] = origin.get("source_tag", "")
    frame["QC"] = True

    notes = []
    recorder_time = pd.Series(frame["Recorder Time"].to_numpy(), index=frame.index)
    drift = (recorder_time - frame.index.to_series()).abs()
    for when in drift.index[drift > RECORDER_TIME_TOLERANCE]:
        notes.append(
            Note(
                comment=(
                    f"Recorder Time {recorder_time[when]} is far from the check "
                    f"time {when}. It is passed through unchanged; do not trust it."
                ),
                message_type="warning",
                code=RECORDER_TIME_CODE,
                series_type="CheckSeries",
                start_time=when,
                end_time=when,
            )
        )
    return CheckFrame(
        frame,
        item_info=item_info,
        item_names=[item["item_name"] for item in items],
        item_format=check.metadata.get("item_format"),
        notes=notes,
    )
