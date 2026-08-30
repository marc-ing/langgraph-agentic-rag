import re
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ADMIN_HTML = (PROJECT_ROOT / "app/web/admin.html").read_text(encoding="utf-8")
ADMIN_JS = (PROJECT_ROOT / "app/web/static/admin.js").read_text(encoding="utf-8")
DEMO_JS = (PROJECT_ROOT / "app/web/static/demo.js").read_text(encoding="utf-8")


def test_admin_console_does_not_use_browser_native_dialogs():
    native_dialog = re.compile(r"\b(?:window\.)?(?:alert|confirm|prompt)\s*\(")

    assert native_dialog.search(ADMIN_JS) is None


def test_admin_console_has_accessible_custom_confirmation_dialog():
    assert 'id="confirm-dialog" class="modal-backdrop" hidden' in ADMIN_HTML
    assert 'role="alertdialog"' in ADMIN_HTML
    assert 'aria-describedby="confirm-dialog-message"' in ADMIN_HTML
    assert 'id="confirm-dialog-cancel"' in ADMIN_HTML
    assert 'id="confirm-dialog-confirm"' in ADMIN_HTML


def test_all_existing_confirmation_flows_use_the_shared_dialog():
    assert ADMIN_JS.count("await confirmAction({") == 6
    for label in (
        "删除知识库",
        "递归删除目录",
        "删除文档",
        "删除用户",
        "删除用户组",
        "确认移动",
    ):
        assert f'confirmLabel: "{label}"' in ADMIN_JS


def test_admin_console_has_database_backed_provider_settings_form():
    for element_id in (
        "settings-section",
        "provider-settings-form",
        "embedding-provider",
        "embedding-api-key",
        "rerank-provider",
        "rerank-api-key",
        "llm-provider",
        "llm-api-key",
        "test-embedding-button",
        "test-rerank-button",
        "test-llm-button",
        "save-provider-settings-button",
    ):
        assert f'id="{element_id}"' in ADMIN_HTML
    assert 'type="password"' in ADMIN_HTML
    assert 'api("/admin/provider-settings")' in ADMIN_JS
    assert 'api("/admin/provider-settings/test"' in ADMIN_JS
    assert 'use_saved_api_key' in ADMIN_JS
    assert 'api_key_configured' in ADMIN_JS
    assert re.search(r"\bconfig\.api_key\b", ADMIN_JS) is None


def test_demo_citations_open_location_view_with_source_line_fragment():
    assert "/citations/${data.citation_id}/view${fragment}" in DEMO_JS
    assert "data.location?.line_start" in DEMO_JS
