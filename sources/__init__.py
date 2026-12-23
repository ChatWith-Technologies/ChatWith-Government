"""ChatWith Sources: Government Data Library, connectors, local SQLite FTS5 index, and gap curator."""

from sources.connectors import ConnectorResult, OFFLINE_FAMILY_FIXTURES, fetch_source
from sources.curator import CoverageGap, IntegrationProposal, SourceCurator
from sources.indexer import LocalSourceIndex
from sources.library import SourceEntry, SourceLibrary

__all__ = [
    "ConnectorResult",
    "CoverageGap",
    "IntegrationProposal",
    "LocalSourceIndex",
    "OFFLINE_FAMILY_FIXTURES",
    "SourceCurator",
    "SourceEntry",
    "SourceLibrary",
    "fetch_source",
]
