"""Every GraphQL document must be valid against the introspected schema."""

from __future__ import annotations

from pathlib import Path

import pytest
from graphql import build_schema, parse, validate

from kamome.adapters.suwayomi import queries

SCHEMA_PATH = Path(queries.__file__).with_name("schema.graphql")


@pytest.fixture(scope="module")
def schema():  # type: ignore[no-untyped-def]
    return build_schema(SCHEMA_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", sorted(queries.ALL))
def test_document_is_valid(schema, name: str) -> None:  # type: ignore[no-untyped-def]
    errors = validate(schema, parse(queries.ALL[name]))
    assert errors == [], [e.message for e in errors]


def test_no_deprecated_extension_repo_setting() -> None:
    # Suwayomi replaced settings.extensionRepos with extension stores.
    assert all("extensionRepos" not in doc for doc in queries.ALL.values())
