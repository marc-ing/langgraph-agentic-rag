# Database migrations

Create a migration after changing SQLAlchemy models:

```bash
uv run alembic revision --autogenerate -m "describe change"
```

Apply all migrations:

```bash
uv run alembic upgrade head
```

Current head: `0014_model_provider_settings`.

`0014` adds the singleton `model_provider_settings` table. Provider API keys are
stored only as ciphertext; the encryption root key remains in
`RAG_PROVIDER_SETTINGS_ENCRYPTION_KEY` and must not be changed after credentials
have been saved.
