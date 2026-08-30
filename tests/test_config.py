import pytest

from app.core.config import Settings


def test_settings_load_rag_prefixed_environment(monkeypatch):
    monkeypatch.setenv("RAG_APP_NAME", "test-rag")
    monkeypatch.setenv("RAG_APP_ENV", "test")
    monkeypatch.setenv("RAG_DOCS_ENABLED", "false")

    settings = Settings(_env_file=None)

    assert settings.app_name == "test-rag"
    assert settings.app_env == "test"
    assert settings.docs_enabled is False


def test_database_url_uses_async_mysql_driver():
    settings = Settings(
        _env_file=None,
        mysql_host="db.internal",
        mysql_port=3307,
        mysql_database="rag_test",
        mysql_user="rag_user",
        mysql_password="a password/with-specials",
    )

    assert settings.database_url.drivername == "mysql+asyncmy"
    assert settings.database_url.host == "db.internal"
    assert settings.database_url.port == 3307
    assert settings.database_url.database == "rag_test"
    assert settings.database_url.username == "rag_user"
    assert settings.mysql_password.get_secret_value() == "a password/with-specials"
    assert settings.database_url.password == "a password/with-specials"


def test_minio_endpoint_is_normalized_and_region_can_be_blank():
    settings = Settings(
        _env_file=None,
        minio_endpoint=" storage.internal:9000/ ",
        minio_region=" ",
    )

    assert settings.minio_endpoint == "storage.internal:9000"
    assert settings.minio_region is None


def test_ingestion_worker_durations_can_be_configured(monkeypatch):
    monkeypatch.setenv("RAG_INGESTION_WORKER_LEASE_SECONDS", "120")
    monkeypatch.setenv("RAG_INGESTION_WORKER_RETRY_BASE_SECONDS", "15")
    monkeypatch.setenv("RAG_INGESTION_WORKER_POLL_SECONDS", "0.5")
    monkeypatch.setenv("RAG_INGESTION_WORKER_SPOOL_MAX_BYTES", "1048576")

    settings = Settings(_env_file=None)

    assert settings.ingestion_worker_lease_seconds == 120
    assert settings.ingestion_worker_retry_base_seconds == 15
    assert settings.ingestion_worker_poll_seconds == 0.5
    assert settings.ingestion_worker_spool_max_bytes == 1048576


def test_ocr_limits_and_provider_can_be_configured(monkeypatch):
    monkeypatch.setenv("RAG_OCR_PROVIDER", "disabled")
    monkeypatch.setenv("RAG_OCR_MIN_CONFIDENCE", "0.72")
    monkeypatch.setenv("RAG_OCR_MAX_IMAGES_PER_DOCUMENT", "25")
    monkeypatch.setenv("RAG_OCR_MAX_IMAGE_PIXELS", "12000000")

    settings = Settings(_env_file=None)

    assert settings.ocr_provider == "disabled"
    assert settings.ocr_min_confidence == 0.72
    assert settings.ocr_max_images_per_document == 25
    assert settings.ocr_max_image_pixels == 12_000_000


def test_chunk_limits_can_be_configured(monkeypatch):
    monkeypatch.setenv("RAG_CHUNK_MAX_CHARS", "900")
    monkeypatch.setenv("RAG_CHUNK_OVERLAP_CHARS", "90")
    monkeypatch.setenv("RAG_CHUNK_MAX_CHUNKS_PER_DOCUMENT", "500")
    monkeypatch.setenv("RAG_CHUNK_PREVIEW_MAX_BYTES", "2097152")

    settings = Settings(_env_file=None)

    assert settings.chunk_max_chars == 900
    assert settings.chunk_overlap_chars == 90
    assert settings.chunk_max_chunks_per_document == 500
    assert settings.chunk_preview_max_bytes == 2_097_152


def test_chunk_overlap_must_be_smaller_than_chunk_size():
    try:
        Settings(_env_file=None, chunk_max_chars=400, chunk_overlap_chars=400)
    except ValueError as exc:
        assert "RAG_CHUNK_OVERLAP_CHARS" in str(exc)
    else:
        raise AssertionError("invalid chunk overlap was accepted")


def test_embedding_requires_qdrant_endpoint_and_model():
    with pytest.raises(ValueError, match="RAG_QDRANT_ENABLED"):
        Settings(
            _env_file=None,
            embedding_provider="http",
            embedding_endpoint="https://embedding.example/v1/embeddings",
            embedding_model="model-a",
        )
    with pytest.raises(ValueError, match="RAG_EMBEDDING_MODEL"):
        Settings(
            _env_file=None,
            qdrant_enabled=True,
            embedding_provider="http",
            embedding_endpoint="https://embedding.example/v1/embeddings",
        )


def test_qdrant_and_embedding_settings_are_normalized():
    settings = Settings(
        _env_file=None,
        qdrant_enabled=True,
        qdrant_url="http://qdrant.internal:6333/",
        embedding_provider="http",
        embedding_endpoint=" https://embedding.example/v1/embeddings ",
        embedding_model="model-a",
        embedding_dimension=768,
    )

    assert settings.qdrant_url == "http://qdrant.internal:6333"
    assert settings.embedding_endpoint == "https://embedding.example/v1/embeddings"
    assert settings.embedding_dimension == 768


def test_rerank_requires_endpoint_and_model_and_normalizes_configuration():
    with pytest.raises(ValueError, match="RAG_RERANK_ENDPOINT"):
        Settings(_env_file=None, rerank_provider="http", rerank_model="model-r")
    with pytest.raises(ValueError, match="RAG_RERANK_MODEL"):
        Settings(
            _env_file=None,
            rerank_provider="http",
            rerank_endpoint="https://rerank.example/v1/rerank",
        )

    settings = Settings(
        _env_file=None,
        rerank_provider="http",
        rerank_endpoint=" https://rerank.example/v1/rerank ",
        rerank_model="model-r",
    )
    assert settings.rerank_endpoint == "https://rerank.example/v1/rerank"
    assert settings.rerank_model == "model-r"


def test_production_rejects_default_minio_credentials():
    try:
        Settings(
            _env_file=None,
            app_env="production",
            admin_password="production-admin-password",
            admin_session_secret="a-production-secret-that-is-long-enough",
            minio_access_key="production-access-key",
            minio_secure=True,
        )
    except ValueError as exc:
        assert "RAG_MINIO_SECRET_KEY must be changed" in str(exc)
    else:
        raise AssertionError("production accepted the default MinIO secret")


def production_settings(**overrides):
    values = {
        "_env_file": None,
        "app_env": "production",
        "admin_password": "production-admin-password",
        "admin_session_secret": "a-production-session-secret-that-is-long-enough",
        "provider_settings_encryption_key": (
            "a-stable-provider-encryption-key-that-is-long-enough"
        ),
        "minio_access_key": "production-access-key",
        "minio_secret_key": "production-secret-key",
        "minio_secure": True,
        "qdrant_enabled": True,
    }
    values.update(overrides)
    return Settings(**values)


def test_production_can_boot_before_database_provider_settings_are_created():
    settings = production_settings()

    assert settings.embedding_provider == "disabled"
    assert settings.rerank_provider == "disabled"
    assert settings.llm_provider == "disabled"


def test_production_environment_provider_fallback_requires_https():
    with pytest.raises(ValueError, match="RAG_LLM_ENDPOINT must use https"):
        production_settings(
            llm_provider="http",
            llm_endpoint="http://llm.internal/v1/chat/completions",
            llm_model="model-a",
        )
