"""Diagnose the 1957 "Recorder Time" problem. READ-ONLY: changes nothing.

Some check records on the archive have a Recorder Time in 1957 instead of the
time of the check. The bad integer is the true "mowsecs" (Ministry of Works
seconds, counted from 1940-01-01) MINUS 2**31, to the second. We want to know
WHERE that happens. This script looks at every place the number passes through:

    1. THIS MACHINE'S EXPORT CODE (no server needed). It runs hydrobot's real
       write path (check_to_xml_structure + write_hilltop_xml) on a few
       timestamps, reads the integer back out of the XML file, and compares it
       to plain arithmetic. If your Python / numpy / pandas build handles
       integers differently (the classic case is a 32-bit int on Windows),
       this is where it shows.

    2. WHAT THE SERVER HOLDS. It fetches the check series from the check HTS
       and from the archive HTS as RAW XML text, takes the Recorder Time integer
       straight out of the text (no whurl, no pandas), and compares it with the
       mowsecs of the record's own check time. Every row is classified:
       "matches", "clock drift", "exactly 2**31 out", "1940/1970 epoch mix-up",
       and so on.

    3. WHAT WHURL MAKES OF IT. The same XML is parsed by whurl and compared with
       plain arithmetic, to rule the parser in or out.

    4. RAW vs ARCHIVE, for check times present in both.

Usage:

    python scripts/try_recorder_time.py CONFIG.yaml "Site Name" \\
        "Check Pressure [Atmospheric Pressure]" [--days 365] [--show 10]

    python scripts/try_recorder_time.py --selftest-only    # part 1 only, offline

CONFIG.yaml is the same file try_provider_live.py uses (a ``provider_params:``
block). The archive check series is read from ``archive_base_url`` and
``archive_check_hts_filename``; leave those out to skip the archive.

For every fetch it prints the request URL, so you can paste it into a browser.

HOW TO READ THE RESULT
    * Part 1 wrong on this machine      -> the bug is in the local write path /
                                           environment. Run it on the machine
                                           that did the uploads.
    * Part 1 fine, part 2 archive bad   -> not today's code on this machine.
                                           An older version, another machine, or
                                           something between the file and the
                                           archive (the import into Hilltop).
    * Part 2: diff is ALWAYS exactly    -> a bit-level artifact (a bit being
      2**31                                dropped). Not a calendar mistake.
    * Part 2: diff varies / is a        -> a real conversion mistake (wrong
      calendar-like number                 epoch, units, or timezone).
    * Part 2: raw fine, archive bad     -> corruption happened on the way to the
                                           archive, after the raw data.
    * Part 3 disagrees with arithmetic  -> whurl's parser is at fault (and the
                                           stored integer may be fine).
"""

import argparse
import platform
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timedelta
from importlib import metadata
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

EPOCH = datetime(1940, 1, 1)  # mowsecs zero
UNIX_GAP = 946771200  # seconds between 1940-01-01 and 1970-01-01
ONE_DAY = 86400
TWO31 = 2**31
TWO32 = 2**32
WRAP_DATE = EPOCH + timedelta(seconds=TWO31)  # 2008-01-19 03:14:08


def mowsecs(when: datetime) -> int:
    """Seconds since 1940-01-01, by plain arithmetic. No numpy, no pandas."""
    return int((when - EPOCH).total_seconds())


def from_mowsecs(seconds: int) -> datetime:
    """The datetime a mowsecs integer stands for, by plain arithmetic."""
    return EPOCH + timedelta(seconds=seconds)


def heading(text: str) -> None:
    """Print a section heading."""
    print(f"\n{'=' * 78}\n{text}\n{'=' * 78}")


def version(package: str) -> str:
    """The installed version of a package, or why we couldn't tell."""
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return "not installed"


# -----------------------------------------------------------------------------
# Part 0: the environment
# -----------------------------------------------------------------------------


def show_environment() -> None:
    """Print what this machine's Python is made of. Include it in any report."""
    heading("0. THIS MACHINE")
    print(f"platform        : {platform.platform()}")
    print(f"python          : {sys.version.split()[0]} ({platform.architecture()[0]})")
    print(f"numpy           : {np.__version__}")
    print(f"pandas          : {pd.__version__}")
    print(f"whurl           : {version('whurl')}")
    print(f"hydrobot        : {version('hydrobot')}")
    print(f"np.dtype(int)   : {np.dtype(int)}   <- int32 here would be a smoking gun")
    print(f"np.int_ max     : {np.iinfo(np.int_).max}")
    print(f"sys.maxsize     : {sys.maxsize}")
    print(f"2**31 reached at: {WRAP_DATE}  (mowsecs 2**31)")


# -----------------------------------------------------------------------------
# Part 1: hydrobot's own write path, on this machine
# -----------------------------------------------------------------------------

SELFTEST_TIMES = [
    "2007-06-01 09:00:00",  # mowsecs below 2**31: cannot overflow
    "2008-01-19 03:14:07",  # the last second below 2**31
    "2008-01-19 03:14:09",  # just past it
    "2025-10-22 11:09:00",  # the record we know went wrong
    "2026-11-19 09:30:00",  # recent
]


def write_path_selftest() -> bool:
    """Run hydrobot's real XML export on a few times. Return True if all fine."""
    heading("1. THIS MACHINE'S WRITE PATH (hydrobot export -> XML file -> read back)")
    try:
        from whurl.schemas.responses import GetDataResponse

        from hydrobot import data_structure
    except Exception as error:  # we want to SEE it
        print(f"Could not import the export code: {type(error).__name__}: {error}")
        return False

    item_info = {
        "item_name": "Check Pressure",
        "item_format": "F",
        "divisor": 1,
        "units": "hPa",
        "number_format": "####.#",
    }
    recorder = {
        "item_name": "Recorder Time",
        "item_format": "D",
        "divisor": "1",
        "units": "",
        "number_format": "###",
    }
    comment = {
        "item_name": "Comment",
        "item_format": "S",
        "divisor": "1",
        "units": "",
        "number_format": "###",
    }
    source_info = {
        "ts_type": "StdCheckSeries",
        "data_type": "SimpleTimeSeries",
        "interpolation": "Discrete",
        "item_format": "45",
    }

    print(
        f"{'check time':<20} {'expected':>11} {'written':>11} {'whurl reads back':<20} verdict"
    )
    all_fine = True
    with tempfile.TemporaryDirectory() as folder:
        for stamp in SELFTEST_TIMES:
            when = datetime.fromisoformat(stamp)
            expected = mowsecs(when)
            frame = pd.DataFrame(
                {"Value": [1009.0], "Comment": ["selftest"]},
                index=pd.DatetimeIndex([when], name="Time"),
            )
            try:
                blob = data_structure.check_to_xml_structure(
                    item_info_dicts=[item_info, recorder, comment],
                    check_data_source_name="Atmospheric Pressure",
                    check_data_source_info=source_info,
                    check_item_info=item_info,
                    check_data=frame,
                    site="Selftest Site",
                    check_data_selector=["Value", "Recorder Time", "Comment"],
                )
                path = Path(folder) / "selftest.xml"
                data_structure.write_hilltop_xml([blob], str(path))
                text = path.read_text(encoding="utf-8")
                entry = ET.fromstring(text).find(".//E")
                written = int(entry.findtext("I2"))
            except Exception as error:
                print(f"{stamp:<20} FAILED {type(error).__name__}: {error}")
                all_fine = False
                continue

            try:
                parsed = GetDataResponse.from_xml(text).measurements[0]
                read_back = str(parsed.data.timeseries["Recorder Time"].iloc[0])
            except Exception as error:
                read_back = f"({type(error).__name__})"

            fine = written == expected
            all_fine &= fine
            note = "ok" if fine else f"WRONG by {expected - written} s"
            print(f"{stamp:<20} {expected:>11} {written:>11} {read_back:<20} {note}")

    print()
    if all_fine:
        print("This machine's export writes the right integer for every time above.")
    else:
        print("This machine's export writes a WRONG integer. Look at the rows above.")
    return all_fine


# -----------------------------------------------------------------------------
# Part 2: what the server holds, as raw text
# -----------------------------------------------------------------------------


def fetch_raw(base_url, hts, site, measurement, from_date, to_date):
    """Fetch a check series as RAW XML text. Returns ``(url, text)``."""
    from whurl.client import HilltopClient
    from whurl.schemas.requests import GetDataRequest

    client = HilltopClient(base_url=base_url, hts_endpoint=hts)
    try:
        request = GetDataRequest(
            base_url=str(client.base_url),
            hts_endpoint=str(client.hts_endpoint),
            site=site,
            measurement=measurement,
            from_datetime=from_date,
            to_datetime=to_date,
            ts_type="CheckSeries",
        )
        url = request.gen_url()
        response = client.session.get(url)
        return url, response.text
    finally:
        client.close()


def extract_rows(text: str) -> list[dict]:
    """Take check records out of Hilltop XML, with the Recorder Time as WRITTEN.

    Only the standard library is used, so nothing converts or "fixes" the
    numbers on the way. Each row has the check time, its mowsecs, and the
    Recorder Time exactly as the server sent it (``stored_text``), plus that as
    an integer (``stored``) when it is one.
    """
    rows = []
    root = ET.fromstring(text)
    for measurement in root.iter("Measurement"):
        source = measurement.find("DataSource")
        data = measurement.find("Data")
        if source is None or data is None or source.findtext("TSType") != "CheckSeries":
            continue
        names = {
            int(info.get("ItemNumber")): info.findtext("ItemName")
            for info in source.findall("ItemInfo")
        }
        recorder_item = next(
            (n for n, name in names.items() if name == "Recorder Time"), None
        )
        value_item = min(names) if names else None
        if recorder_item is None:
            print(
                f"  (series {source.get('Name')!r} has no Recorder Time item: {names})"
            )
            continue
        for entry in data.findall("E"):
            stamp = entry.findtext("T")
            if data.get("DateFormat") == "mowsecs":
                check_mow = int(stamp)
                check_time = from_mowsecs(check_mow)
            else:
                check_time = datetime.fromisoformat(stamp)
                check_mow = mowsecs(check_time)
            stored_text = (entry.findtext(f"I{recorder_item}") or "").strip()
            try:
                stored = int(stored_text)
            except ValueError:
                stored = None
            rows.append(
                {
                    "check_time": check_time,
                    "check_mow": check_mow,
                    "stored_text": stored_text,
                    "stored": stored,
                    "value": entry.findtext(f"I{value_item}"),
                }
            )
    return rows


def classify(row: dict) -> str:
    """Say what is wrong (if anything) with a row's Recorder Time."""
    stored, expected = row["stored"], row["check_mow"]
    if stored is None:
        return "blank" if not row["stored_text"] else "not an integer"
    diff = expected - stored
    if diff == 0:
        return "ok: equals the check time"
    if abs(diff) <= ONE_DAY:
        return "ok: within a day (real recorder clock)"
    if diff == TWO31:
        return "BAD: check time minus 2**31, exactly"
    if abs(diff - TWO31) <= ONE_DAY:
        return "BAD: about 2**31 out (within a day)"
    if diff == TWO32:
        return "BAD: signed 32-bit wrap (check time minus 2**32)"
    if diff == UNIX_GAP or diff == -UNIX_GAP:
        return "BAD: off by the 1940/1970 epoch gap"
    return "BAD: some other offset"


def describe_diff(seconds: int) -> str:
    """A difference in seconds, as seconds, days and years."""
    return (
        f"{seconds} s = {seconds / ONE_DAY:,.2f} days = {seconds / 31556952:,.3f} years"
    )


def analyse(label: str, url: str, text: str, show: int) -> list[dict]:
    """Print everything we can see about one source. Returns its rows."""
    print(f"\n--- {label}")
    print(f"request: {url}")
    try:
        rows = extract_rows(text)
    except ET.ParseError as error:
        print(f"Not XML ({error}). The server said:\n{text[:400]}")
        return []
    if not rows:
        print(f"No check records. The start of what the server said:\n{text[:400]}")
        return []

    for row in rows:
        row["verdict"] = classify(row)
    counts = Counter(row["verdict"] for row in rows)
    print(
        f"{len(rows)} check records, {rows[0]['check_time']} to {rows[-1]['check_time']}"
    )
    for verdict, count in sorted(counts.items(), key=lambda item: -item[1]):
        print(f"  {count:6d}  {verdict}")

    bad = [row for row in rows if row["verdict"].startswith("BAD")]
    if bad:
        diffs = Counter(row["check_mow"] - row["stored"] for row in bad)
        print("\nDistinct (check time - stored) among the BAD rows:")
        for diff, count in diffs.most_common(8):
            print(f"  {count:6d} x  {describe_diff(diff)}")
        if len(diffs) == 1 and next(iter(diffs)) == TWO31:
            print("  -> EVERY bad row is out by exactly 2**31: a bit-level artifact.")
        elif len(diffs) > 1:
            print("  -> the offset VARIES: not a single fixed bit or constant.")
        print(
            f"\nBad rows span {min(r['check_time'] for r in bad)} to "
            f"{max(r['check_time'] for r in bad)}"
        )
        before = [r for r in rows if r["check_mow"] < TWO31]
        if before:
            bad_before = sum(r["verdict"].startswith("BAD") for r in before)
            print(
                f"Records whose true mowsecs is below 2**31 (before {WRAP_DATE}): "
                f"{len(before)}, of which bad: {bad_before}. An overflow can ONLY "
                f"affect records after that date."
            )
        else:
            print(f"(No records before {WRAP_DATE}, so that test can't be made here.)")
        # Which bad rows have the top bit cleared?
        cleared = sum(
            r["stored"] == (r["check_mow"] & 0x7FFFFFFF)
            for r in bad
            if r["stored"] >= 0
        )
        print(
            f"Bad rows where stored == check_mowsecs & 0x7FFFFFFF: {cleared} of {len(bad)}"
        )

    good = [row for row in rows if row["verdict"].startswith("ok")]
    if good and bad:
        print(
            f"\nGood rows span {min(r['check_time'] for r in good)} to "
            f"{max(r['check_time'] for r in good)}"
        )

    if show:
        what = "BAD rows" if bad else "rows (none are bad)"
        print(f"\nFirst {show} {what}:")
        print(
            f"{'check time':<20} {'stored':>12} {'expected':>11} {'diff':>12}  "
            f"stored as mowsecs / as unix"
        )
        for row in (bad or rows)[:show]:
            stored = row["stored"]
            if stored is None:
                print(f"{row['check_time']!s:<20} {row['stored_text']!r}")
                continue
            as_mow = from_mowsecs(stored)
            try:
                as_unix = datetime(1970, 1, 1) + timedelta(seconds=stored)
            except OverflowError:
                as_unix = "n/a"
            print(
                f"{row['check_time']!s:<20} {stored:>12} {row['check_mow']:>11} "
                f"{row['check_mow'] - stored:>12}  {as_mow:%Y-%m-%d %H:%M} / {as_unix}"
            )
    return rows


# -----------------------------------------------------------------------------
# Part 3: does whurl agree with plain arithmetic?
# -----------------------------------------------------------------------------


def whurl_agreement(label: str, text: str, rows: list[dict]) -> None:
    """Parse the same XML with whurl and compare with plain arithmetic."""
    print(f"\n--- whurl parse of {label}")
    from whurl.schemas.responses import GetDataResponse

    usable = [row for row in rows if row["stored"] is not None]
    if not usable:
        print("nothing to compare")
        return
    try:
        parsed = GetDataResponse.from_xml(text)
        frame = next(
            m.data.timeseries
            for m in parsed.measurements
            if "Recorder Time" in m.data.timeseries.columns
        )
    except Exception as error:
        print(f"whurl could not parse it: {type(error).__name__}: {error}")
        return
    ours = [from_mowsecs(row["stored"]) for row in usable]
    theirs = list(pd.to_datetime(frame["Recorder Time"]).dt.to_pydatetime())
    if len(ours) != len(theirs):
        print(f"whurl returned {len(theirs)} rows but the text has {len(ours)}")
        return
    different = [
        (a, b) for a, b in zip(ours, theirs, strict=True) if pd.isna(b) or a != b
    ]
    if not different:
        print(f"whurl agrees with plain arithmetic on all {len(ours)} rows.")
        print("-> the parser is not what turns a good integer into a bad date.")
    else:
        print(
            f"whurl DISAGREES with plain arithmetic on {len(different)} of {len(ours)}"
        )
        for a, b in different[:5]:
            print(f"   arithmetic says {a}, whurl says {b}")


# -----------------------------------------------------------------------------
# Part 4: raw vs archive
# -----------------------------------------------------------------------------


def compare_sources(raw_rows: list[dict], archive_rows: list[dict], show: int) -> None:
    """Compare Recorder Time for check times present in both sources."""
    heading("4. RAW CHECK HTS vs ARCHIVE, for the same check times")
    raw = {row["check_mow"]: row for row in raw_rows}
    archive = {row["check_mow"]: row for row in archive_rows}
    both = sorted(set(raw) & set(archive))
    print(
        f"in both: {len(both)}   only in raw: {len(set(raw) - set(archive))}   "
        f"only in archive: {len(set(archive) - set(raw))}"
    )
    differing = [m for m in both if raw[m]["stored"] != archive[m]["stored"]]
    print(f"of the shared check times, Recorder Time differs for {len(differing)}")
    for m in differing[:show]:
        a, b = raw[m], archive[m]
        print(
            f"  {a['check_time']}  raw {a['stored']}  archive {b['stored']}  "
            f"(archive - raw = {None if None in (a['stored'], b['stored']) else b['stored'] - a['stored']})"
        )


# -----------------------------------------------------------------------------


def main() -> None:
    """Run the parts that apply."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("config", nargs="?")
    ap.add_argument("site", nargs="?")
    ap.add_argument(
        "check_measurement",
        nargs="?",
        help='e.g. "Check Pressure [Atmospheric Pressure]"',
    )
    ap.add_argument(
        "--days", type=int, default=365, help="how far back to read (default 365)"
    )
    ap.add_argument(
        "--show", type=int, default=10, metavar="N", help="example rows to print"
    )
    ap.add_argument(
        "--selftest-only", action="store_true", help="only part 1; needs no server"
    )
    args = ap.parse_args()

    show_environment()
    selftest_ok = write_path_selftest()
    if args.selftest_only:
        return
    if not (args.config and args.site and args.check_measurement):
        ap.error(
            "give CONFIG.yaml, a site and a check measurement (or --selftest-only)"
        )

    with open(args.config) as f:
        params = yaml.safe_load(f)["provider_params"]
    to_date = datetime.now()
    from_date = to_date - timedelta(days=args.days)

    heading("2. WHAT THE SERVER HOLDS (raw XML, Recorder Time integer as sent)")
    sources = [
        ("CHECK HTS (raw data)", params["base_url"], params["check_hts_filename"])
    ]
    if params.get("archive_base_url") and params.get("archive_check_hts_filename"):
        sources.append(
            (
                "ARCHIVE",
                params["archive_base_url"],
                params["archive_check_hts_filename"],
            )
        )
    else:
        print(
            "(no archive_base_url / archive_check_hts_filename in the config: archive skipped)"
        )

    fetched = {}
    for label, base_url, hts in sources:
        try:
            url, text = fetch_raw(
                base_url, hts, args.site, args.check_measurement, from_date, to_date
            )
        except Exception as error:  # we want to SEE every failure
            print(f"\n--- {label}\nFAILED  {type(error).__name__}: {error}")
            continue
        fetched[label] = (text, analyse(label, url, text, args.show))

    heading("3. WHAT WHURL MAKES OF THE SAME XML")
    for label, (text, rows) in fetched.items():
        whurl_agreement(label, text, rows)

    if len(fetched) == 2:
        compare_sources(
            fetched["CHECK HTS (raw data)"][1], fetched["ARCHIVE"][1], args.show
        )

    heading("SUMMARY")
    print(
        f"1. this machine's write path: {'fine' if selftest_ok else 'WRONG, see part 1'}"
    )
    for label, (_, rows) in fetched.items():
        bad = sum(row["verdict"].startswith("BAD") for row in rows)
        print(f"2. {label}: {bad} bad of {len(rows)} records")
    print("\nPaste this whole output back for interpretation. It contains the site")
    print("name, check times and check values, and nothing else sensitive.")


if __name__ == "__main__":
    main()
