from app.core.models import Base
import app.models  # noqa: F401


def constraint_by_name(table_name: str, constraint_name: str):
    table = Base.metadata.tables[table_name]
    return next(
        constraint
        for constraint in table.constraints
        if constraint.name == constraint_name
    )


def test_documents_inherit_folder_scope_without_acl_columns():
    table = Base.metadata.tables["documents"]
    folder_constraint = constraint_by_name("documents", "fk_documents_folder")

    assert {column.name for column in table.columns}.isdisjoint(
        {"user_id", "group_id", "acl"}
    )
    assert [column.name for column in folder_constraint.columns] == [
        "knowledge_base_id",
        "folder_id",
    ]
    assert [element.target_fullname for element in folder_constraint.elements] == [
        "folders.knowledge_base_id",
        "folders.id",
    ]


def test_document_versions_are_unique_per_document_and_version_number():
    constraint = constraint_by_name(
        "document_versions",
        "uq_document_versions_number",
    )

    assert [column.name for column in constraint.columns] == [
        "knowledge_base_id",
        "document_id",
        "version_number",
    ]


def test_document_versions_track_normalized_artifact_without_acl_fields():
    table = Base.metadata.tables["document_versions"]

    assert {
        "parser_tool",
        "normalized_schema_version",
        "parsed_storage_bucket",
        "parsed_storage_object_key",
        "parsed_sha256",
        "parsed_asset_manifest",
        "chunk_schema_version",
        "chunk_storage_bucket",
        "chunk_storage_object_key",
        "chunk_sha256",
        "chunk_count",
        "chunked_at",
        "pending_ocr_count",
        "completed_ocr_count",
        "ocr_provider",
        "ocr_completed_at",
        "parsed_at",
    }.issubset(table.columns.keys())
    assert "ck_document_versions_pending_ocr_count_non_negative" == constraint_by_name(
        "document_versions",
        "ck_document_versions_pending_ocr_count_non_negative",
    ).name
    assert "ck_document_versions_completed_ocr_count_non_negative" == (
        constraint_by_name(
            "document_versions",
            "ck_document_versions_completed_ocr_count_non_negative",
        ).name
    )
    assert "ck_document_versions_completed_ocr_requires_provider" == (
        constraint_by_name(
            "document_versions",
            "ck_document_versions_completed_ocr_requires_provider",
        ).name
    )
    assert "ck_document_versions_chunk_count_non_negative" == constraint_by_name(
        "document_versions",
        "ck_document_versions_chunk_count_non_negative",
    ).name
    assert {"user_id", "group_id", "acl"}.isdisjoint(table.columns.keys())


def test_ingestion_job_version_reference_is_document_scoped():
    constraint = constraint_by_name(
        "ingestion_jobs",
        "fk_ingestion_jobs_document_version",
    )

    assert [column.name for column in constraint.columns] == [
        "knowledge_base_id",
        "document_id",
        "document_version_id",
    ]
    assert [element.target_fullname for element in constraint.elements] == [
        "document_versions.knowledge_base_id",
        "document_versions.document_id",
        "document_versions.id",
    ]


def test_ingestion_jobs_include_worker_lease_fields_and_index():
    table = Base.metadata.tables["ingestion_jobs"]

    assert {"claimed_by", "lease_expires_at"}.issubset(table.columns.keys())
    lease_index = next(
        index for index in table.indexes if index.name == "ix_ingestion_jobs_status_lease"
    )
    assert [column.name for column in lease_index.columns] == [
        "status",
        "lease_expires_at",
    ]


def test_document_tables_do_not_introduce_file_level_grants():
    table_names = set(Base.metadata.tables)

    assert "document_user_grants" not in table_names
    assert "document_group_grants" not in table_names
    assert "file_user_grants" not in table_names
    assert "file_group_grants" not in table_names
