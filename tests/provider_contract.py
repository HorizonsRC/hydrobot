"""Contract tests that ANY data provider must pass.

HOW TO USE THIS (for a council writing its own provider)
--------------------------------------------------------
Subclass a contract class in a test file of your own and supply the ``case``
fixture, which says how to reach your provider and what it holds::

    class TestMyProviderCheckSources(CheckSourceContract):
        @pytest.fixture()
        def case(self):
            return SourceCase(provider=MyProvider(...), site="...", ...)

Every test then runs against your provider. The rules being checked are the
ones written in the docstrings in ``hydrobot/providers/protocol.py``: when
they pass, hydrobot can use your provider without changes to anything else.

This file is not collected by pytest on its own (its name doesn't start with
``test_``); the classes are collected where they are subclassed.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import pandas as pd
import pytest

from hydrobot.providers.protocol import SupportsCheckSources
from hydrobot.providers.types import (
    CheckSourceData,
    DataProviderError,
    SourceNotSupportedError,
)


@dataclass
class SourceCase:
    """What a provider's tests must supply to run ``CheckSourceContract``.
    
    Parameters
    ----------
    provider
        An open provider that supports check sources (at least one tag)
        Parameters
        ----------
        provider
            An open provider that supports check sources (at least one tag).
        site
            A site the provider knows, with readings in ``window`` for every tag.
        window
            ``(from_date, to_date)``: a range with readings for every tag.
        empty_window
            A range for the same site with no readings for any tag.
        unknown_site
            A site the provider does not know.
        params
            Per tag, the params needed to read it (``{"SOE": {"measurement": ...}}``)
            A tag not listed is read with no params.
    """

    provider: Any
    site: str
    window: tuple[datetime, datetime]
    empty_window: tuple[datetime, datetime]
    unknown_site: str
    params: dict[str, dict] = field(default_factory=dict)

    def read(self, tag, window=None, site=None, params=None):
        """Read ``tag`` with the case's own settings unless overridden."""
        from_date, to_date = window or self.window
        return self.provider.get_check_source(
            site or self.site,
            tag,
            from_date,
            to_date,
            self.params.get(tag) if params is None else params,
        )


class CheckSourceContract:
    """Rules for the optional ``SupportsCheckSources`` capability."""

    @pytest.fixture()
    def case(self) -> SourceCase:  # noqa: PT004  (subclasses supply it)
        """Supply a ``SourceCase``."""
        raise NotImplementedError("Subclasses must provide the 'case' fixture.")

    @staticmethod
    def tags(case):
        """Return the case's tags, sorted, so failures read the same each time."""
        return sorted(case.provider.check_source_tags())

    # --- capability and tags ---------------------------------------------

    def test_it_is_detected_as_supporting_check_sources(self, case):
        """``isinstance`` must see the capability, since hydrobot relies on it."""
        assert isinstance(case.provider, SupportsCheckSources)

    def test_the_case_covers_at_least_one_tag(self, case):
        """A case with no tags would pass every other test without testing anything."""
        assert self.tags(case)

    def test_tags_are_non_empty_strings(self, case):
        """Tags are short codes that end up in the ``Source`` column."""
        tags = case.provider.check_source_tags()
        assert isinstance(tags, frozenset)
        assert all(isinstance(t, str) and t.strip() for t in tags)

    # --- found -----------------------------------------------------------
    
    def test_every_tag_returns_check_source_data(self, case):
        """Each advertised tag can be read in the case's window."""
        for tag in self.tags(case):
            result = case.read(tag)
            assert isinstance(result, CheckSourceData), tag
            assert not result.data.empty, f"{tag}: the case window should have data"

    def test_data_is_indexed_by_ascending_time(self, case):
        """A DatetimeIndex, sorted, as every other frame is."""
        for tag in self.tags(case):
            index = case.read(tag).data.index
            assert isinstance(index, pd.DatetimeIndex), tag
            assert index.is_monotonic_increasing, tag

    def test_value_column_is_float64(self, case):
        """``Value`` exists and is already numeric: callers don't convert."""
        for tag in self.tags(case):
            data = case.read(tag).data
            assert "Value" in data.columns, tag
            assert data["Value"].dtype == "float64", tag

    def test_readings_fall_inside_the_window(self, case):
        """Nothing outside the asked range is returned."""
        from_date, to_date = case.window
        for tag in self.tags(case):
            index = case.read(tag).data.index
            assert (index >= from_date).all(), tag
            assert (index <= to_date).all(), tag

    def test_origin_records_what_was_asked(self, case):
        """The origin names the tag, site and range requested."""
        from_date, to_date = case.window
        for tag in self.tags(case):
            origin = case.read(tag).metadata["origin"]
            assert origin["source_tag"] == tag
            assert origin["site"] == case.site
            assert origin["from_date"] == from_date
            assert origin["to_date"] == to_date
            assert isinstance(origin["provider"], str), tag
            assert origin["provider"], tag
            assert isinstance(origin["retrieved_at"], datetime)

    def test_the_result_is_the_callers_to_change(self, case):
        """Changing a result must not change what the next read returns."""
        for tag in self.tags(case):
            first = case.read(tag)
            before = first.data.copy()
            first.data["Value"] = -999.0
            first.data["Added"] = 1
            pd.testing.assert_frame_equal(case.read(tag).data, before)

    # --- nothing --------------------------------------------------------

    def test_an_empty_range_is_empty_not_an_error(self, case):
        """No readings in range gives an empty frame, with its origin."""
        for tag in self.tags(case):
            result = case.read(tag, window=case.empty_window)
            assert result.data.empty, tag
            assert "Value" in result.data.colums, tag
            assert result.metadata["origin"]["source_tag"] == tag

    # --- refusals ------------------------------------------------------

    def test_an_unknown_source_is_refused_by_name(self, case):
        """The error names the tag asked for and the tags that exist."""
        with pytest.raises(SourceNotSupportedError) as error:
            case.read("NOPE", params={})
        assert "NOPE" in str(error.value)
        assert self.tags(case)[0] in str(error.value)

    def test_source_not_supported_is_a_provider_error(self, case):
        """Callers only catch ``DataProviderError``."""
        assert issubclass(SourceNotSupportedError, DataProviderError)

    def test_an_unknown_param_is_a_value_error(self, case):
        """A typo in config must not quietly change what is read.

        The error must name the parameter.
        """
        for tag in self.tags(case):
            with pytest.raises(ValueError, match="mesurment"):
                case.read(tag, params={**case.params.get(tag, {}), "mesurment": "x"})

    def test_an_unknown_site_is_a_provider_error(self, case):
        """A site the source doesn't know is a failure, not an empty read."""
        for tag in self.tags(case):
            with pytest.raises(DataProviderError):
                case.read(tag, site=case.unknown_site)

    # --- lifecycle ----------------------------------------------------

    def test_a_closed_provider_cannot_be_read(self, case):
        """After ``close()`` a read fails, however the provider chooses to say so."""
        tag = self.tags(case)[0]
        case.provider.close()
        with pytest.raises(Exception):  # noqa: B017, PT011
            case.read(tag)
