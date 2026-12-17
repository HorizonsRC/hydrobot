"""Audit archive HTS files for bad "Recorder Time" values. READ-ONLY.

Hilltop fills blank Recorder Time cells with a wrong time when check data is
pasted in by hand, and Hydrobot copied those through via its archive fallback.
This walks every archive file in a list, reads the FULL check history of every
site, and finds every record whose Recorder Time is far from the time of the
check itself. It writes a spreadsheet:

    Overview       one row per archive file
    Summary        one row per file / site / check series (the main sheet)
    Affected rows  every flagged record, ready to filter or hand to a repair
    Errors         anything that could not be read, so nothing is silently skipped
    About          the settings used and when it ran

Usage:

    python scripts/audit_recorder_time.py FILES.txt --config CONFIG.yaml

FILES.txt has one archive HTS file per line (blank lines and # comments are
ignored). A line is either just a file name, which uses the archive server from
the config (``provider_params: archive_base_url``) or ``--base-url``, or a full
``https://server/path/,FileName.hts`` to use a different server for that file.
A single file name ending in .hts may be given instead of a list file.

Try it small first:

    python scripts/audit_recorder_time.py FILES.txt --config CONFIG.yaml --list-only
    python scripts/audit_recorder_time.py FILES.txt --config CONFIG.yaml --limit-sites 5

--list-only reads nothing but the site and measurement lists: it shows how the
server names its check series, so you can see the names are what you expect
before spending an hour on the full run.

WHAT COUNTS AS A BAD RECORD
    A record is flagged when it HAS a Recorder Time and that time is more than
    --tolerance-hours (default 24) from the check's own time. Blank Recorder
    Times are not flagged (they are what the bug was filling in), but they are
    counted. A Recorder Time that is present but cannot be read is flagged too.
    The Summary also counts records over 1 hour, 1 day and 1 year out, so you can
    see how sensitive the answer is to the threshold.

Nothing is written to the server. The Recorder Time integer is taken straight
from the XML text (Hilltop stores it as "mowsecs", seconds since 1940-01-01), so
no library can alter it on the way.
"""

import argparse
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from time import sleep

import yaml

EPOCH = datetime(1940, 1, 1)  # mowsecs zero
EXCEL_ROW_LIMIT = 1_000_000  # real limit is 1,048,576; leave headroom
HOUR, DAY, YEAR = 3600, 86400, 31556952


# -----------------------------------------------------------------------------
# Small helpers
# -----------------------------------------------------------------------------


def from_mowsecs(seconds: int) -> datetime:
    """The datetime a mowsecs integer stands for, by plain arithmetic."""
    return EPOCH + timedelta(seconds=seconds)


def parse_check_list(spec: str, default_base_url: str | None) -> list[tuple[str, str]]:
    """Turn the files argument into ``[(base_url, hts_filename), ...]``."""
    if spec.lower().endswith(".hts"):
        lines = [spec]
    else:
        lines = [
            line.strip()
            for line in Path(spec).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
    files = []
    for line in lines:
        if "," in line:
            base_url, hts = (part.strip() for part in line.rsplit(",", 1))
        else:
            base_url, hts = default_base_url, line
        if not base_url:
            sys.exit(
                f"No server for {hts!r}. Give archive_base_url in the config, "
                "--base-url, or write 'https://server/path/,File.hts' in the list."
            )
        files.append((base_url, hts))
    return files


def get_text(session, url: str, retries: int = 3) -> str:
    """GET a URL and return the body text, retrying a few times on failure."""
    last = None
    for attempt in range(retries):
        try:
            response = session.get(url)
            response.raise_for_status()
            return response.text
        except Exception as error:  # network trouble: wait, then try again
            last = error
            if attempt < retries - 1:
                sleep(2**attempt)
    raise last


def root_of(text: str) -> ET.Element:
    """Parse XML text, or raise a ValueError that quotes what we got."""
    try:
        return ET.fromstring(text)
    except ET.ParseError as error:
        raise ValueError(f"not XML ({error}): {text[:200]!r}") from error


def server_error(root: ET.Element) -> str | None:
    """The text of a Hilltop <Error> element, if the response is one."""
    error = root.find(".//Error")
    return None if error is None else (error.text or "error").strip()


# -----------------------------------------------------------------------------
# Asking the server
# -----------------------------------------------------------------------------


def list_sites(session, base_url, hts) -> list[str]:
    """Every site name in an HTS file."""
    from whurl.schemas.requests import SiteListRequest

    url = SiteListRequest(base_url=base_url, hts_endpoint=hts).gen_url()
    root = root_of(get_text(session, url))
    if (message := server_error(root)) is not None:
        raise ValueError(f"SiteList error: {message}")
    return [site.get("Name") for site in root.iter("Site") if site.get("Name")]


def check_series_for(session, base_url, hts, site) -> tuple[list[dict], set[str]]:
    """The check series a site has, and every TSType seen (for diagnosis).

    Returns ``([{"data_source": ..., "candidates": [names to request]}], tstypes)``.
    A check series can be asked for under several names depending on the server,
    so every plausible name is listed, best first.
    """
    from whurl.schemas.requests import MeasurementListRequest

    url = MeasurementListRequest(
        base_url=base_url, hts_endpoint=hts, site=site
    ).gen_url()
    root = root_of(get_text(session, url))
    if (message := server_error(root)) is not None:
        raise ValueError(f"MeasurementList error: {message}")

    found, tstypes = [], set()
    for source in root.iter("DataSource"):
        ts_type = (source.findtext("TSType") or "").strip()
        tstypes.add(ts_type)
        if "check" not in ts_type.lower():
            continue
        name = source.get("Name") or ""
        candidates = []
        for measurement in source.findall("Measurement"):
            item = measurement.get("Name") or ""
            for candidate in (
                (measurement.findtext("RequestAs") or "").strip(),
                item if "[" in item else "",
                f"{item} [{name}]" if item else "",
            ):
                if candidate and candidate not in candidates:
                    candidates.append(candidate)
        if name and name not in candidates:
            candidates.append(name)
        found.append({"data_source": name, "candidates": candidates})
    return found, tstypes


def fetch_check_xml(session, base_url, hts, site, measurement) -> str:
    """Fetch a site's whole check history for one measurement, as raw XML text."""
    from whurl.schemas.requests import GetDataRequest

    url = GetDataRequest(
        base_url=base_url,
        hts_endpoint=hts,
        site=site,
        measurement=measurement,
        from_datetime="Data Start",
        to_datetime="Data End",
        ts_type="CheckSeries",
    ).gen_url()
    return get_text(session, url)


# -----------------------------------------------------------------------------
# Reading the XML
# -----------------------------------------------------------------------------


def parse_stored(text: str) -> tuple[datetime | None, str]:
    """Read a stored Recorder Time. Returns ``(datetime or None, kind)``.

    kind is "blank", "ok" (read fine) or "unreadable". Hilltop normally sends
    an integer (mowsecs); an ISO date is accepted too.
    """
    text = (text or "").strip()
    if not text:
        return None, "blank"
    try:
        return from_mowsecs(int(text)), "ok"
    except ValueError, OverflowError:
        pass
    for parse in (
        datetime.fromisoformat,
        lambda t: datetime.strptime(t, "%Y-%m-%d %H:%M:%S"),
    ):
        try:
            return parse(text), "ok"
        except ValueError:
            continue
    return None, "unreadable"


def extract_rows(text: str) -> list[dict]:
    """Check records from Hilltop XML, with Recorder Time as the server sent it."""
    root = root_of(text)
    rows = []
    for measurement in root.iter("Measurement"):
        source, data = measurement.find("DataSource"), measurement.find("Data")
        if source is None or data is None:
            continue
        if "check" not in (source.findtext("TSType") or "").lower():
            continue
        names = {
            int(info.get("ItemNumber")): info.findtext("ItemName")
            for info in source.findall("ItemInfo")
        }
        number_of = {name: number for number, name in names.items()}
        if "Recorder Time" not in number_of:
            raise ValueError(f"no Recorder Time item (items: {sorted(names.values())})")
        recorder, value = number_of["Recorder Time"], min(names)
        comment = number_of.get("Comment")
        for entry in data.findall("E"):
            stamp = entry.findtext("T")
            if data.get("DateFormat") == "mowsecs":
                check_time = from_mowsecs(int(stamp))
            else:
                check_time = datetime.fromisoformat(stamp)
            rows.append(
                {
                    "data_source": source.get("Name"),
                    "check_time": check_time,
                    "value": entry.findtext(f"I{value}"),
                    "stored_text": (entry.findtext(f"I{recorder}") or "").strip(),
                    "comment": entry.findtext(f"I{comment}") if comment else None,
                }
            )
    return rows


# -----------------------------------------------------------------------------
# Judging one series
# -----------------------------------------------------------------------------


def judge(rows: list[dict], tolerance_seconds: float) -> dict:
    """Add the verdict to each row. Returns the counts for the series."""
    counts = Counter()
    for row in rows:
        stored, kind = parse_stored(row["stored_text"])
        row["stored_dt"], row["kind"] = stored, kind
        row["diff_seconds"] = None
        row["flagged"] = False
        row["reason"] = ""
        if kind == "blank":
            counts["blank"] += 1
            continue
        if kind == "unreadable":
            row["flagged"], row["reason"] = True, "Recorder Time cannot be read"
            counts["unreadable"] += 1
            continue
        diff = (row["check_time"] - stored).total_seconds()
        row["diff_seconds"] = diff
        counts["with_recorder"] += 1
        for label, size in (("gt_1h", HOUR), ("gt_1d", DAY), ("gt_1y", YEAR)):
            if abs(diff) > size:
                counts[label] += 1
        if abs(diff) > tolerance_seconds:
            row["flagged"] = True
            row["reason"] = f"Recorder Time is {abs(diff) / DAY:,.1f} days from check"
    return counts


def audit_site(session, base_url, hts, site, tolerance_seconds) -> dict:
    """Audit every check series of one site. Never raises: problems go in errors."""
    result = {"summaries": [], "details": [], "errors": [], "tstypes": set()}

    def problem(series, error):
        result["errors"].append(
            {
                "File": hts,
                "Site": site,
                "Check series": series,
                "Problem": str(error)[:500],
            }
        )

    try:
        series_list, result["tstypes"] = check_series_for(session, base_url, hts, site)
    except Exception as error:
        problem("(measurement list)", error)
        return result

    for series in series_list:
        used, rows, last_error = None, [], None
        for candidate in series["candidates"]:
            try:
                text = fetch_check_xml(session, base_url, hts, site, candidate)
                root = root_of(text)
                if (message := server_error(root)) is not None:
                    last_error = f"server said: {message}"
                    continue
                rows = extract_rows(text)
            except Exception as error:
                last_error = error
                continue
            if rows:
                used = candidate
                break
        if used is None:
            if last_error is not None:
                problem(
                    series["data_source"],
                    f"no readable data under any name tried "
                    f"{series['candidates']}: {last_error}",
                )
            # no error and no rows: the series is simply empty
            result["summaries"].append(
                summary_row(
                    hts, site, series["data_source"], "", [], {}, "no check data"
                )
            )
            continue

        counts = judge(rows, tolerance_seconds)
        status = "AFFECTED" if any(row["flagged"] for row in rows) else "clean"
        result["summaries"].append(
            summary_row(hts, site, series["data_source"], used, rows, counts, status)
        )
        for row in rows:
            if row["flagged"]:
                result["details"].append(detail_row(hts, site, used, row))
    return result


def summary_row(hts, site, data_source, requested_as, rows, counts, status) -> dict:
    """One line of the Summary sheet."""
    flagged = [row for row in rows if row["flagged"]]
    diffs = Counter(
        round(row["diff_seconds"]) for row in flagged if row["diff_seconds"] is not None
    )
    common, common_n = diffs.most_common(1)[0] if diffs else (None, None)
    stored = [row["stored_dt"] for row in flagged if row["stored_dt"] is not None]
    return {
        "File": hts,
        "Site": site,
        "Data source": data_source,
        "Requested as": requested_as,
        "Status": status,
        "Check records": len(rows),
        "Flagged": len(flagged),
        "% flagged": round(100 * len(flagged) / len(rows), 1) if rows else None,
        "Blank Recorder Time": counts.get("blank", 0),
        "Unreadable": counts.get("unreadable", 0),
        ">1 hour out": counts.get("gt_1h", 0),
        ">1 day out": counts.get("gt_1d", 0),
        ">1 year out": counts.get("gt_1y", 0),
        "First check": min((r["check_time"] for r in rows), default=None),
        "Last check": max((r["check_time"] for r in rows), default=None),
        "First flagged check": min((r["check_time"] for r in flagged), default=None),
        "Last flagged check": max((r["check_time"] for r in flagged), default=None),
        "Earliest bad Recorder Time": min(stored, default=None),
        "Latest bad Recorder Time": max(stored, default=None),
        "Most common offset (s)": common,
        "...how many rows": common_n,
    }


def detail_row(hts, site, requested_as, row) -> dict:
    """One line of the Affected rows sheet."""
    return {
        "File": hts,
        "Site": site,
        "Measurement": requested_as,
        "Check time": row["check_time"],
        "Check value": row["value"],
        "Recorder Time (as stored)": row["stored_text"],
        "Recorder Time (as date)": row["stored_dt"],
        "Check time minus Recorder Time (s)": row["diff_seconds"],
        "Days apart": (
            None if row["diff_seconds"] is None else round(row["diff_seconds"] / DAY, 2)
        ),
        "Reason": row["reason"],
        "Comment": row["comment"],
    }


# -----------------------------------------------------------------------------
# The spreadsheet
# -----------------------------------------------------------------------------


def write_workbook(path, overview, summary, details, errors, about) -> list[str]:
    """Write the workbook (or CSVs if openpyxl is missing). Returns messages."""
    import pandas as pd

    messages = []
    frames = {
        "Overview": pd.DataFrame(overview),
        "Summary": pd.DataFrame(summary),
        "Affected rows": pd.DataFrame(details),
        "Errors": pd.DataFrame(
            errors, columns=["File", "Site", "Check series", "Problem"]
        ),
        "About": pd.DataFrame(about, columns=["Setting", "Value"]),
    }
    if len(frames["Affected rows"]) > EXCEL_ROW_LIMIT:
        csv_path = Path(path).with_name(Path(path).stem + "_affected_rows.csv")
        frames["Affected rows"].to_csv(csv_path, index=False)
        messages.append(
            f"{len(details):,} affected rows is too many for one sheet: written to {csv_path}"
        )
        frames["Affected rows"] = frames["Affected rows"].head(1000)

    try:
        import openpyxl  # noqa: F401
    except ImportError:
        for name, frame in frames.items():
            csv_path = Path(path).with_name(
                f"{Path(path).stem}_{name.replace(' ', '_')}.csv"
            )
            frame.to_csv(csv_path, index=False)
        messages.append(
            "openpyxl is not installed (pip install openpyxl): wrote CSV files instead"
        )
        return messages

    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for name, frame in frames.items():
            frame.to_excel(writer, sheet_name=name, index=False)
            sheet = writer.sheets[name]
            sheet.freeze_panes = "A2"
            if len(frame.columns):
                sheet.auto_filter.ref = sheet.dimensions
            for cell in sheet[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="305496")
                cell.alignment = Alignment(wrap_text=True, vertical="center")
            for number, column in enumerate(frame.columns, start=1):
                longest = max(
                    [len(str(column))] + [len(str(v)) for v in frame[column].head(200)]
                )
                sheet.column_dimensions[get_column_letter(number)].width = min(
                    max(10, longest + 2), 60
                )
            for row in sheet.iter_rows(min_row=2):
                for cell in row:
                    if hasattr(cell.value, "year"):
                        cell.number_format = "yyyy-mm-dd hh:mm:ss"
        # Highlight affected series on the Summary sheet.
        sheet = writer.sheets["Summary"]
        status_col = (
            list(frames["Summary"].columns).index("Status") + 1
            if len(frames["Summary"])
            else None
        )
        if status_col:
            for row in sheet.iter_rows(min_row=2):
                if row[status_col - 1].value == "AFFECTED":
                    for cell in row:
                        cell.fill = PatternFill("solid", fgColor="FCE4D6")
    return messages


# -----------------------------------------------------------------------------


def main() -> None:
    """Run the audit."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("files", help="list file of archive HTS files, or one File.hts")
    ap.add_argument(
        "--config", help="hydrobot config with provider_params (for archive_base_url)"
    )
    ap.add_argument("--base-url", help="archive server URL, if not in the config")
    ap.add_argument("--out", default="recorder_time_audit.xlsx")
    ap.add_argument("--tolerance-hours", type=float, default=24.0)
    ap.add_argument(
        "--workers",
        type=int,
        default=4,
        help="parallel sites (default 4; 1 is gentlest)",
    )
    ap.add_argument("--timeout", type=int, default=120, help="seconds per request")
    ap.add_argument("--site-filter", help="only sites whose name contains this text")
    ap.add_argument(
        "--limit-sites",
        type=int,
        help="only the first N sites of each file (for a trial)",
    )
    ap.add_argument(
        "--list-only", action="store_true", help="show check series names; read no data"
    )
    args = ap.parse_args()

    default_url = args.base_url
    if args.config and not default_url:
        with open(args.config) as f:
            default_url = (
                yaml.safe_load(f).get("provider_params", {}).get("archive_base_url")
            )
    files = parse_check_list(args.files, default_url)

    from whurl.client import HilltopClient

    tolerance = args.tolerance_hours * HOUR
    overview, summary, details, errors = [], [], [], []
    started = datetime.now()

    try:
        for base_url, hts in files:
            print(f"\n=== {hts}   ({base_url})")
            client = HilltopClient(
                base_url=base_url, hts_endpoint=hts, timeout=args.timeout
            )
            file_summary_start = len(summary)
            try:
                sites = list_sites(client.session, base_url, hts)
            except Exception as error:
                print(f"FAILED to list sites: {type(error).__name__}: {error}")
                errors.append(
                    {
                        "File": hts,
                        "Site": "",
                        "Check series": "(site list)",
                        "Problem": str(error)[:500],
                    }
                )
                overview.append(
                    {"File": hts, "Sites scanned": 0, "Status": "COULD NOT READ"}
                )
                client.close()
                continue
            if args.site_filter:
                sites = [s for s in sites if args.site_filter.lower() in s.lower()]
            if args.limit_sites:
                sites = sites[: args.limit_sites]
            print(f"{len(sites)} sites to scan")

            tstypes = Counter()
            if args.list_only:
                for site in sites:
                    try:
                        series, seen = check_series_for(
                            client.session, base_url, hts, site
                        )
                    except Exception as error:
                        print(f"  {site}: FAILED {error}")
                        continue
                    tstypes.update(seen)
                    for item in series:
                        print(
                            f"  {site}: {item['data_source']!r}  will try: {item['candidates']}"
                        )
                print(f"TSTypes seen in this file: {dict(tstypes)}")
                client.close()
                continue

            with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
                jobs = {
                    pool.submit(
                        audit_site, client.session, base_url, hts, site, tolerance
                    ): site
                    for site in sites
                }
                for done, job in enumerate(as_completed(jobs), start=1):
                    result = job.result()
                    summary += result["summaries"]
                    details += result["details"]
                    errors += result["errors"]
                    tstypes.update(result["tstypes"])
                    affected = sum(
                        s["Status"] == "AFFECTED" for s in result["summaries"]
                    )
                    print(
                        f"[{done}/{len(sites)}] {jobs[job]}: {len(result['summaries'])} check "
                        f"series, {affected} affected, {len(result['errors'])} errors"
                    )
            client.close()

            mine = summary[file_summary_start:]
            overview.append(
                {
                    "File": hts,
                    "Status": (
                        "AFFECTED"
                        if any(s["Status"] == "AFFECTED" for s in mine)
                        else "clean"
                    ),
                    "Sites scanned": len(sites),
                    "Check series found": len(mine),
                    "Series with data": sum(s["Check records"] > 0 for s in mine),
                    "Series affected": sum(s["Status"] == "AFFECTED" for s in mine),
                    "Check records": sum(s["Check records"] for s in mine),
                    "Flagged records": sum(s["Flagged"] for s in mine),
                    "Errors": sum(e["File"] == hts for e in errors),
                }
            )
            if not mine:
                print(
                    f"No check series found. TSTypes the server listed: {dict(tstypes)}"
                )
    except KeyboardInterrupt:
        print("\nInterrupted: writing what has been collected so far.")

    if args.list_only:
        return

    summary.sort(key=lambda row: (-row["Flagged"], row["File"], row["Site"]))
    details.sort(key=lambda row: (row["File"], row["Site"], row["Check time"]))
    about = [
        ("Run started", started.strftime("%Y-%m-%d %H:%M:%S")),
        ("Run finished", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        ("Files", "; ".join(hts for _, hts in files)),
        (
            "Flag a record when Recorder Time is more than (hours) from the check time",
            args.tolerance_hours,
        ),
        ("Blank Recorder Times", "counted, not flagged"),
        ("Site filter", args.site_filter or "(none)"),
        ("Site limit per file", args.limit_sites or "(none)"),
        (
            "Note",
            "Read-only. Recorder Time is the integer exactly as the server sent it.",
        ),
    ]
    messages = write_workbook(args.out, overview, summary, details, errors, about)

    print("\n" + "=" * 70)
    for row in overview:
        print(
            f"{row['File']}: {row.get('Status')}  "
            f"{row.get('Series affected', 0)} series affected, "
            f"{row.get('Flagged records', 0):,} flagged records"
        )
    print(
        f"{len(details):,} flagged records in {sum(s['Status'] == 'AFFECTED' for s in summary)} "
        f"series; {len(errors)} errors"
    )
    for message in messages:
        print(message)
    print(f"Wrote {args.out}")
    if errors:
        print(
            "Some things could not be read: see the Errors sheet before trusting a 'clean'."
        )


if __name__ == "__main__":
    main()
