from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from keeya_api.infra.database import reset_engine_cache
from migrations.schema import companies, metadata, source_files, users


def _bootstrap_recent_upload_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    database_url = f"sqlite:///{tmp_path / 'recent_upload_index.db'}"
    engine = create_engine(database_url)
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(companies.insert().values(id="company_demo", name="Demo Company"))
        connection.execute(companies.insert().values(id="company_other", name="Other Company"))
        connection.execute(users.insert().values(id="user_finance_1", email="finance@example.com"))
        connection.execute(users.insert().values(id="user_other", email="other@example.com"))
    engine.dispose()
    monkeypatch.setenv("KEEYA_DATABASE_URL", database_url)
    reset_engine_cache()
    return database_url


def _insert_source_file(
    database_url: str,
    *,
    company_id: str = "company_demo",
    created_at: datetime,
    source_file_id: str,
    uploader_id: str = "user_finance_1",
) -> None:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                source_files.insert().values(
                    id=source_file_id,
                    company_id=company_id,
                    storage_key=f"source_files/{company_id}/{source_file_id}.pdf",
                    mime_type="application/pdf",
                    file_size=9,
                    checksum=f"{source_file_id}:checksum",
                    source_channel="desktop",
                    uploader_id=uploader_id,
                    created_at=created_at,
                    updated_at=created_at,
                )
            )
    finally:
        engine.dispose()


@pytest.fixture(autouse=True)
def clear_recent_index() -> None:
    from keeya_api.infra import recent_upload_index

    recent_upload_index.clear()


def test_memory_index_preserves_upload_order_and_filters_scope() -> None:
    from keeya_api.infra import recent_upload_index

    now = datetime(2026, 4, 17, 12, 0, tzinfo=UTC)
    recent_upload_index.push(
        company_id="company_demo",
        actor_id="actor_finance_1",
        source_file_id="file_old",
        uploaded_at=now - timedelta(seconds=301),
    )
    recent_upload_index.push(
        company_id="company_demo",
        actor_id="actor_finance_1",
        source_file_id="file_invoice_1",
        uploaded_at=now - timedelta(seconds=60),
    )
    recent_upload_index.push(
        company_id="company_demo",
        actor_id="actor_finance_1",
        source_file_id="file_invoice_2",
        uploaded_at=now - timedelta(seconds=30),
    )
    recent_upload_index.push(
        company_id="company_demo",
        actor_id="actor_other",
        source_file_id="file_other_actor",
        uploaded_at=now - timedelta(seconds=10),
    )
    recent_upload_index.push(
        company_id="company_other",
        actor_id="actor_finance_1",
        source_file_id="file_other_company",
        uploaded_at=now - timedelta(seconds=10),
    )

    assert recent_upload_index.list_recent(
        company_id="company_demo",
        actor_id="actor_finance_1",
        now=now,
        window_sec=300,
    ) == ["file_invoice_1", "file_invoice_2"]


def test_memory_index_dedupes_by_latest_push_position() -> None:
    from keeya_api.infra import recent_upload_index

    now = datetime(2026, 4, 17, 12, 0, tzinfo=UTC)
    recent_upload_index.push(
        company_id="company_demo",
        actor_id="actor_finance_1",
        source_file_id="file_invoice_1",
        uploaded_at=now - timedelta(seconds=50),
    )
    recent_upload_index.push(
        company_id="company_demo",
        actor_id="actor_finance_1",
        source_file_id="file_invoice_2",
        uploaded_at=now - timedelta(seconds=40),
    )
    recent_upload_index.push(
        company_id="company_demo",
        actor_id="actor_finance_1",
        source_file_id="file_invoice_1",
        uploaded_at=now - timedelta(seconds=30),
    )

    assert recent_upload_index.list_recent(
        company_id="company_demo",
        actor_id="actor_finance_1",
        now=now,
    ) == ["file_invoice_2", "file_invoice_1"]


def test_db_fallback_filters_company_and_uploader_and_returns_recent_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.infra import recent_upload_index

    database_url = _bootstrap_recent_upload_db(tmp_path, monkeypatch)
    now = datetime(2026, 4, 17, 12, 0, tzinfo=UTC)
    for index in range(6):
        _insert_source_file(
            database_url,
            source_file_id=f"file_recent_{index}",
            created_at=now - timedelta(seconds=60 - index),
        )
    _insert_source_file(
        database_url,
        source_file_id="file_expired",
        created_at=now - timedelta(seconds=301),
    )
    _insert_source_file(
        database_url,
        source_file_id="file_other_company",
        company_id="company_other",
        created_at=now - timedelta(seconds=1),
    )
    _insert_source_file(
        database_url,
        source_file_id="file_other_uploader",
        uploader_id="user_other",
        created_at=now - timedelta(seconds=1),
    )

    try:
        assert recent_upload_index.list_recent(
            company_id="company_demo",
            actor_id="actor_finance_1",
            uploader_id="user_finance_1",
            now=now,
            window_sec=300,
            limit=5,
        ) == [
            "file_recent_1",
            "file_recent_2",
            "file_recent_3",
            "file_recent_4",
            "file_recent_5",
        ]
    finally:
        reset_engine_cache()


def test_db_fallback_fails_closed_without_uploader(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from keeya_api.infra import recent_upload_index

    database_url = _bootstrap_recent_upload_db(tmp_path, monkeypatch)
    now = datetime(2026, 4, 17, 12, 0, tzinfo=UTC)
    _insert_source_file(
        database_url,
        source_file_id="file_recent_1",
        created_at=now - timedelta(seconds=30),
    )

    try:
        assert recent_upload_index.list_recent(
            company_id="company_demo",
            actor_id="actor_finance_1",
            uploader_id=None,
            now=now,
        ) == []
    finally:
        reset_engine_cache()
