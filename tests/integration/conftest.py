"""Fixtures shared by integration modules: the throwaway Consent Managers and
the in-process client of test_ingestion.py, for the lifecycle tests."""

from tests.integration.test_ingestion import client, world  # noqa: F401  registers the fixtures
