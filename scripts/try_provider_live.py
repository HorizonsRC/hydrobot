"""Smoke test: run every provider read against the REAL server, once.

Our unit tests use fake clients, so nothing in them proves that the keyword
arguments the provider hands to whurl (datetimes, ts_type values,
show_quality...) are what your whurl actually accepts. This does.

    python scripts/try_provider_live.py CONFIG.yaml "Site Name" "Measurement Name" \
        [--check "Check Measurement Name"] [--soe "SoE Measurement Name"]

``--check`` also reads the HTP check source and ``--soe`` the SOE one, then
runs a few probes that must fail (or come back empty) in a specific way, and
prints PASS or FAIL for each. Check data is sparse, so those reads look back
``--source-days`` (default 365), not ``--days``.

CONFIG.yaml is any hydrobot config that has a ``provider_params:`` block.
Each read is run on its own, so one failure doesn't hide the others. For every
read it prints the request URL it used: paste it into a browser to see exactly
what the server sends back.
"""

import argparse
import traceback
from datetime import datetime, timedelta

import yaml

from hydrobot.providers.horizons import HorizonsProvider, HorizonsProviderConfig
from hydrobot.providers.types import (
    DataProviderError,
    SiteInfo,
    SourceNotSupportedError,
)

# Set by --traceback: print the full traceback of every failed read.
SHOW_TRACEBACKS = False


def show(label, read, rows=0):
    """Run one read; print what came back, or what went wrong.

    ``rows`` > 0 also prints that many rows from each end of the data, so the
    VALUES can be eyeballed (are the data sensible? are the numvers plausible?),
    not just the column types.
    """
    print(f"\n=== {label}")
    try:
        result = read()
    except Exception as e:  # deliberately broad: we want to SEE every failure
        print(f"FAILED  {type(e).__name__}: {e}")
        if SHOW_TRACEBACKS:
            traceback.print_exc()
        return
    if isinstance(result, SiteInfo):
        # The full metadata is dozens of fields; just show the point of the test.
        print(f"code: {result.code}   ({len(result.metadata)} other fields returned)")
    elif hasattr(result, "data"):
        print(f"rows: {len(result.data)}")
        # Column TYPES matter: "Quality" arriving as text once broke resume_point.
        print(f"columns: { {c: str(t) for c, t in result.data.dtypes.items()} }")
        if len(result.data):
            index = result.data.index
            print(f"index: {index.dtype}    {index.min()}   to  {index.max()}")
            if rows:
                print(result.data.head(rows).to_string())
                if len(result.data) > rows:
                    print("    ...")
                    print(result.data.tail(rows).to_string(header=False))
        origin = result.metadata.get("origin", {})
        if "units" in result.metadata:
            print(f"units: {result.metadata['units']!r}")
        print(f"request_url: {origin.get('request_url')}")
    else:
        print(f"result: {result!r}")


def probe(label, read, expect):
    """Run a read that should fail in a particular way; say whether it did.

    ``expect`` is an exception type, or ``"empty"`` for "no rows, but a
    ``Value`` column". The message is printed so its wording can be read.
    """
    print(f"\n--- probe: {label}")
    try:
        result = read()
    except Exception as e:  # deliberately broad: we want to SEE every outcome
        ok = expect != "empty" and isinstance(e, expect)
        print(f"{'PASS' if ok else 'FAIL'}  {type(e).__name__}: {e}")
        return
    if expect == "empty":
        ok = result.data.empty and "Value" in result.data.columns
        print(f"{'PASS' if ok else 'FAIL'}  rows: {len(result.data)}")
    else:
        origin = result.metadata.get("origin", {})
        print(
            f"FAIL  expected {expect.__name__} but the read succeeded: "
            f"{len(result.data)} rows\n      request_url: {origin.get('request_url')}"
        )


def with_typo(measurement):
    """Misspell a measurement name where Hilltop will notice.

    Text AFTER the closing bracket of ``Item [Data Source]`` is not checked,
    so the typo goes inside the bracket when there is one.
    """
    if measurement.endswith("]"):
        return measurement[:-1] + "X]"
    return measurement + " TYPO"


def check_source_probes(provider, site, tag, measurement):
    """Reads of one check source that must be refused or empty, never data."""
    params = {"measurement": measurement}
    long_ago = (datetime(2000, 1, 1), datetime(2000, 1, 2))
    probe(
        f"{tag}: a range with no data is empty, not an error",
        lambda: provider.get_check_source(site, tag, *long_ago, params),
        "empty",
    )
    probe(
        f"{tag}: an unknown site is a provider error",
        lambda: provider.get_check_source(
            "No Such Site At Nowhere", tag, *long_ago, params
        ),
        DataProviderError,
    )
    probe(
        f"{tag}: a wrong measurement name is a provider error",
        lambda: provider.get_check_source(
            site, tag, *long_ago, {"measurement": with_typo(measurement)}
        ),
        DataProviderError,
    )
    probe(
        f"{tag}: a mistyped parameter is a value error",
        lambda: provider.get_check_source(site, tag, *long_ago, {"mesurement": "x"}),
        ValueError,
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("config")
    ap.add_argument("site")
    ap.add_argument("measurement")
    ap.add_argument("--check", help="check measurement name (optional)")
    ap.add_argument("--soe", help="SoE measurement name (optional)")
    ap.add_argument(
        "--traceback", action="store_true", help="print the traceback of failed reads"
    )
    ap.add_argument("--days", type=int, default=3, help="how far back to read")
    ap.add_argument(
        "--source-days",
        type=int,
        default=365,
        help="how far back to read check sources (their data is sparse)",
    )
    ap.add_argument(
        "--show",
        type=int,
        default=0,
        metavar="N",
        help="also print N rows from each end of every result",
    )
    args = ap.parse_args()
    global SHOW_TRACEBACKS
    SHOW_TRACEBACKS = args.traceback

    with open(args.config) as f:
        params = yaml.safe_load(f)["provider_params"]
    to_date = datetime.now()
    from_date = to_date - timedelta(days=args.days)
    source_from = to_date - timedelta(days=args.source_days)
    site, measurement = args.site, args.measurement

    # The provider keeps its connections open between reads and closes them
    # when this block ends. Every read below reuses the same connections, which
    # is also a check that one read doesn't break the next.
    with HorizonsProvider(HorizonsProviderConfig(**params)) as provider:
        show("get_site_info", lambda: provider.get_site_info(site))
        show(
            "get_standard",
            lambda: provider.get_standard(site, measurement, from_date, to_date),
            args.show,
        )
        show(
            "get_quality",
            lambda: provider.get_quality(site, measurement, from_date, to_date),
            args.show,
        )
        if args.check:
            show(
                "get_check",
                lambda: provider.get_check(site, args.check, from_date, to_date),
                args.show,
            )
        show(
            "last_processed_time",
            lambda: provider.last_processed_time(site, measurement),
        )

        # Check sources: one read each, then the probes.
        sources = {"HTP": args.check, "SOE": args.soe}
        for tag, source_measurement in sources.items():
            if source_measurement:
                show(
                    f"get_check_source {tag}",
                    lambda tag=tag, m=source_measurement: provider.get_check_source(
                        site, tag, source_from, to_date, {"measurement": m}
                    ),
                    args.show,
                )
                check_source_probes(provider, site, tag, source_measurement)
        print(f"\nadvertised tags: {sorted(provider.check_source_tags())}")
        probe(
            "an unknown tag is refused by name",
            lambda: provider.get_check_source(
                site, "NOPE", source_from, to_date, {"measurement": "x"}
            ),
            SourceNotSupportedError,
        )


if __name__ == "__main__":
    main()
