"""The DataProvider protocol: what hydrobot needs from any data source.

A provider is everything source-specific. The rest of hydrobot asks it
questions in hydrobot's own vocabulary and never sees Hilltop, SQL or
whatever sits behind it. Each method's docstring is a CONTRACT: every
provider must behave exactly as described, including in the empty cases.
"""


from collections.abc import Mapping
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from hydrobot.providers.types import (
    CheckData, 
    CheckSourceData,
    QualityData,
    SiteInfo,
    StandardData
)



class DataProvider(Protocol):
    """Provides processor-ready data.

    Everything here is REQUIRED. A provider may also support the optional
    capabilities below (``SupportsCheckSources``). Whoever builds a provider
    closes it: the Processor never does.
    """

    def close(self) -> None:
        """Release connections. The provider can't be used afterwards."""
        ...

    def get_standard(
        self, site: str, measurement: str, from_date: datetime, to_date: datetime
    ) -> StandardData:
        """Return standard data and associated metadata.

        Contract every provider must follow:

        *   Data found: returned with metadata keys ``item_name``,
            ``item_format``, ``divisor``, ``units`` and ``number_format``.
        *   Every read records ``metadata["origin"]`` (see ``Origin`` in
            types.py): where the data came from and when.
        *   No data at all in the range: return EMPTY data and metadata. Not an
            error; the caller reports it.
        *   Data returned but not this measurement (almost certainly a wrong
            name): raise DataProviderError.
        *   The data is already scaled by its divisor; callers must not
            divide again.
        """
        ...

    def get_quality(
        self,
        site: str,
        measurement: str,
        from_date: datetime,
        to_date: datetime,
    ) -> QualityData:
        """Return the quality-code series for a standard measurement.

        Contract:

        *   One column of integer quality codes, indexed by time.
        *   A measurement with no quality series (normal for unprocessed data) gives
            EMPTY data, never an error.
        *   Raise DataProviderError only if the source returns more than one
            matching series, since then we can't know which is right.
        """
        ...

    def get_check(
        self,
        site: str,
        measurement: str,
        from_date: datetime,
        to_date: datetime,
    ) -> CheckData:
        """Return check datta, with one column per item, and its metadata.

        Contract:

        *   ``data`` has one column per item, named by item name (e.g. the check
            value, "Recorder Time", "Comment"), already typed and scaled.
            Callers must not re-apply formats or divisors.
        *   ``metadata["items"]`` lists each item's ``item_name``,
            ``item_format``, ``divisor``, ``units`` and ``number_format``, in
            the same order as the columns of ``data``.
            ``metadata["item_format"]`` is the data-source-level item format.
        *   ``metadata["origin"]`` is always set (see ``Origin``).
        *   No matching check series (or no data in range): EMPTY data (the
            metadata holds only the origin), not an error; the caller reports it.
        *   Raise DataProviderError only if more than one series matches.
        *   Only ``measurement`` is searched for; there is no fallback to
            another name.
        """
        ...

    def last_processed_time(self, site: str, measurement: str) -> datetime | None:
        """Return the timestamp from which new processing should resume.

        None if this series has never been archived.
        """
        ...

    def get_site_info(self, site: str) -> SiteInfo:
        """Return information about a site, including its short code."""
        ...


@runtime_checkable
class SupportsCheckSources(Protocol):
    """OPTIONAL: more than one place check data comes from.
    
    A run can draw check data from several sources (the council's own field
    checks, state-of-environment measurements, hydro inspections, depth
    profiles), and each is plotted with its own marker. Where one lives (a
    second Hilltop file, a SQL table, a spreadsheet) is the provider's
    business. Hydrobot only knows each source's TAG, a short code such as 
    ``SOE``, which is also the ``Source`` value in the check frame.
    
    Detect it with ``isinstance(provider, SupportsCheckSources)``. A provider
    without it still works; a run that declares check sources then fails with a
    clear error instead of reading nothing.
    """

    def check_source_tags(self) -> frozenset[str]:
        """Return the tags of the check sources this provider can read.
        
        Contract:
        
        *   A set of non-empty strings. It must not change while the provider
            is open.
        """
        ...

    def get_check_source(
        self,
        site: str,
        source: str,
        from_date: datetime,
        to_date: datetime,
        params: Mapping[str, Any] | None = None,
    ) -> CheckSourceData:
        """Return the readings of one check source, with metadata.
        
        ``params`` holds options for this source that the run config supplies
        (usually ``measurement``, for sources kept as series). What each
        source accepts is the provider's to document.
        
        Contract
        
        *    Found: a ``CheckSourceData`` (see types.py): indexed by time,
             ascending, with a float64 ``Value`` column, already typed and
             scaled. Callers must not convert.
        *    ``metadata["origin"]`` is always set, with ``source_tag`` equal to
             ``source``, and the ``site``, ``from_date`` and ``to_date`` that
             were asked. Origin fields that mean nothing for this source (the
             ``hts`` of a SQL table) are empty strings.
        *    Nothing in the range: EMPTY data that still has the ``Value``
             column, and an origin. Not an error; the caller reports it.
        *    ``source`` key the source does not understand: raise
             ``ValueError`` naming it. A typo in config must not quietly change what is
             read.
        *    A site the source doesn't know: raise ``DataProviderError``.
        *    The result is the caller's to change. Modifying it must not affect
             a later read (return a copy of anything cached).
        """
        ...
