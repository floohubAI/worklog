"""Seed historical relay rows with the original writer in synthetic databases."""

from tests.test_context import write_historical_relay
from worklog_store import metadata, timestamp


LEGACY_WRITES = {"claim", "checkpoint", "handoff"}


def seed_legacy_action(db, command, request):
    return write_historical_relay(db, metadata(db), command, request, timestamp())
