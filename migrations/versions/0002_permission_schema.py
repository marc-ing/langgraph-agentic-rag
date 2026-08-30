"""Create the folder-level permission schema.

Revision ID: 0002_permission_schema
Revises: 0001_baseline
Create Date: 2026-08-27
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "0002_permission_schema"
down_revision: str | Sequence[str] | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "knowledge_bases",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("root_folder_id", sa.String(length=36), nullable=True),
        sa.Column("permission_version", sa.BigInteger(), server_default=sa.text("1"), nullable=False),
        sa.Column("content_version", sa.BigInteger(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "ACTIVE",
                "DISABLED",
                name="knowledge_base_status",
                native_enum=False,
                create_constraint=True,
            ),
            server_default="ACTIVE",
            nullable=False,
        ),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("row_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint("content_version > 0", name=op.f("ck_knowledge_bases_content_version_positive")),
        sa.CheckConstraint("permission_version > 0", name=op.f("ck_knowledge_bases_permission_version_positive")),
        sa.CheckConstraint("row_version > 0", name=op.f("ck_knowledge_bases_row_version_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_bases")),
        sa.UniqueConstraint("name", name=op.f("uq_knowledge_bases_name")),
    )

    op.create_table(
        "kb_users",
        sa.Column("username", sa.String(length=100), nullable=False),
        sa.Column("display_name", sa.String(length=100), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "ACTIVE",
                "DISABLED",
                name="knowledge_user_status",
                native_enum=False,
                create_constraint=True,
            ),
            server_default="ACTIVE",
            nullable=False,
        ),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("row_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint("row_version > 0", name=op.f("ck_kb_users_row_version_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kb_users")),
        sa.UniqueConstraint("username", name=op.f("uq_kb_users_username")),
    )

    op.create_table(
        "user_groups",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "ACTIVE",
                "DISABLED",
                name="user_group_status",
                native_enum=False,
                create_constraint=True,
            ),
            server_default="ACTIVE",
            nullable=False,
        ),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("row_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint("row_version > 0", name=op.f("ck_user_groups_row_version_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_groups")),
        sa.UniqueConstraint("name", name=op.f("uq_user_groups_name")),
    )

    op.create_table(
        "folders",
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("parent_id", sa.String(length=36), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("is_root", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "ACTIVE",
                "DELETED",
                name="folder_status",
                native_enum=False,
                create_constraint=True,
            ),
            server_default="ACTIVE",
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("row_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint(
            "(is_root = 1 AND parent_id IS NULL) OR "
            "(is_root = 0 AND parent_id IS NOT NULL)",
            name=op.f("ck_folders_root_parent_consistent"),
        ),
        sa.CheckConstraint("row_version > 0", name=op.f("ck_folders_row_version_positive")),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id"],
            ["knowledge_bases.id"],
            name=op.f("fk_folders_knowledge_base_id_knowledge_bases"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id", "parent_id"],
            ["folders.knowledge_base_id", "folders.id"],
            name="fk_folders_parent_same_knowledge_base",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_folders")),
        sa.UniqueConstraint("knowledge_base_id", "id", name="uq_folders_knowledge_base_id_id"),
        sa.UniqueConstraint("knowledge_base_id", "parent_id", "name", name="uq_folders_sibling_name"),
    )
    op.create_index("ix_folders_knowledge_base_status", "folders", ["knowledge_base_id", "status"])
    op.create_index("ix_folders_parent_id", "folders", ["parent_id"])

    op.create_foreign_key(
        "fk_knowledge_bases_root_folder",
        "knowledge_bases",
        "folders",
        ["id", "root_folder_id"],
        ["knowledge_base_id", "id"],
        ondelete="RESTRICT",
    )

    op.create_table(
        "group_members",
        sa.Column("group_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["user_groups.id"],
            name=op.f("fk_group_members_group_id_user_groups"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["kb_users.id"],
            name=op.f("fk_group_members_user_id_kb_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("group_id", "user_id", name=op.f("pk_group_members")),
    )
    op.create_index("ix_group_members_user_id", "group_members", ["user_id"])

    op.create_table(
        "folder_closure",
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("ancestor_id", sa.String(length=36), nullable=False),
        sa.Column("descendant_id", sa.String(length=36), nullable=False),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.CheckConstraint("depth >= 0", name=op.f("ck_folder_closure_depth_non_negative")),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id", "ancestor_id"],
            ["folders.knowledge_base_id", "folders.id"],
            name="fk_folder_closure_ancestor",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id", "descendant_id"],
            ["folders.knowledge_base_id", "folders.id"],
            name="fk_folder_closure_descendant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "knowledge_base_id",
            "ancestor_id",
            "descendant_id",
            name=op.f("pk_folder_closure"),
        ),
    )
    op.create_index(
        "ix_folder_closure_kb_descendant",
        "folder_closure",
        ["knowledge_base_id", "descendant_id"],
    )

    op.create_table(
        "folder_user_grants",
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("folder_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("granted_by", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id", "folder_id"],
            ["folders.knowledge_base_id", "folders.id"],
            name="fk_folder_user_grants_folder",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["kb_users.id"],
            name=op.f("fk_folder_user_grants_user_id_kb_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "knowledge_base_id",
            "folder_id",
            "user_id",
            name=op.f("pk_folder_user_grants"),
        ),
    )
    op.create_index("ix_folder_user_grants_user_id", "folder_user_grants", ["user_id"])

    op.create_table(
        "folder_group_grants",
        sa.Column("knowledge_base_id", sa.String(length=36), nullable=False),
        sa.Column("folder_id", sa.String(length=36), nullable=False),
        sa.Column("group_id", sa.String(length=36), nullable=False),
        sa.Column("granted_by", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["knowledge_base_id", "folder_id"],
            ["folders.knowledge_base_id", "folders.id"],
            name="fk_folder_group_grants_folder",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["user_groups.id"],
            name=op.f("fk_folder_group_grants_group_id_user_groups"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "knowledge_base_id",
            "folder_id",
            "group_id",
            name=op.f("pk_folder_group_grants"),
        ),
    )
    op.create_index("ix_folder_group_grants_group_id", "folder_group_grants", ["group_id"])


def downgrade() -> None:
    op.drop_table("folder_group_grants")
    op.drop_table("folder_user_grants")
    op.drop_table("folder_closure")
    op.drop_table("group_members")
    op.drop_constraint("fk_knowledge_bases_root_folder", "knowledge_bases", type_="foreignkey")
    op.drop_table("folders")
    op.drop_table("user_groups")
    op.drop_table("kb_users")
    op.drop_table("knowledge_bases")
