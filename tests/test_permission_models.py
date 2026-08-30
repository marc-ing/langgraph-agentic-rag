from app.core.models import Base
import app.models  # noqa: F401


def test_permission_schema_contains_only_folder_level_grants():
    table_names = set(Base.metadata.tables)

    assert table_names == {
        "audit_logs",
        "citations",
        "change_event_cursors",
        "change_events",
        "demo_sessions",
        "document_versions",
        "documents",
        "folder_closure",
        "folder_group_grants",
        "folder_user_grants",
        "folders",
        "group_members",
        "ingestion_jobs",
        "kb_users",
        "knowledge_bases",
        "model_provider_settings",
        "user_groups",
    }
    assert "file_user_grants" not in table_names
    assert "file_group_grants" not in table_names


def test_folder_closure_primary_key_is_tenant_scoped():
    table = Base.metadata.tables["folder_closure"]

    assert [column.name for column in table.primary_key.columns] == [
        "knowledge_base_id",
        "ancestor_id",
        "descendant_id",
    ]


def test_folder_grants_are_unique_per_scope_and_principal():
    user_grants = Base.metadata.tables["folder_user_grants"]
    group_grants = Base.metadata.tables["folder_group_grants"]

    assert [column.name for column in user_grants.primary_key.columns] == [
        "knowledge_base_id",
        "folder_id",
        "user_id",
    ]
    assert [column.name for column in group_grants.primary_key.columns] == [
        "knowledge_base_id",
        "folder_id",
        "group_id",
    ]


def test_knowledge_base_root_folder_uses_same_knowledge_base_constraint():
    table = Base.metadata.tables["knowledge_bases"]
    constraint = next(
        item
        for item in table.foreign_key_constraints
        if item.name == "fk_knowledge_bases_root_folder"
    )

    assert [column.name for column in constraint.columns] == ["id", "root_folder_id"]
    assert [element.target_fullname for element in constraint.elements] == [
        "folders.knowledge_base_id",
        "folders.id",
    ]
