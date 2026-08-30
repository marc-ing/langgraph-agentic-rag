# 配置说明

应用使用 `RAG_` 前缀的环境变量。完整变量及本地开发默认值见仓库根目录的 [`.env.example`](../.env.example)。

## 初始化

```bash
cp .env.example .env
```

`.env` 只用于本地开发，已经被 `.gitignore` 排除。部署环境应使用 Secret Manager、Kubernetes Secret 或等价的密钥注入方式，不要将真实凭据写入镜像或提交到 Git。

## 必须替换的本地默认值

| 变量 | 用途 | 注意事项 |
|---|---|---|
| `RAG_ADMIN_PASSWORD` | 管理员密码 | 非开发环境不得使用 `change-me` |
| `RAG_ADMIN_SESSION_SECRET` | 签名管理员 Session Cookie | 使用独立高强度随机值 |
| `RAG_PROVIDER_SETTINGS_ENCRYPTION_KEY` | 加密数据库中的 Provider API Key | 必须稳定保存；更换后旧密文无法解密 |
| `RAG_MYSQL_ROOT_PASSWORD` | Docker Compose MySQL root 密码 | 仅由容器初始化使用 |
| `RAG_MYSQL_PASSWORD` | 应用数据库账号密码 | 不应与 root 密码相同 |
| `RAG_MINIO_ACCESS_KEY` / `RAG_MINIO_SECRET_KEY` | MinIO 应用凭据 | 生产环境应使用最小权限凭据 |
| `RAG_DOC_CONVERTER_TOKEN` | DOC 转换网关认证 | 启用 DOC 转换时必须替换开发 Token |

可用以下命令生成随机值：

```bash
openssl rand -hex 32
```

## 应用与管理会话

| 变量 | 说明 |
|---|---|
| `RAG_APP_ENV` | `development`、`test` 或生产环境名称 |
| `RAG_LOG_LEVEL` | 日志级别 |
| `RAG_DOCS_ENABLED` | 是否启用 OpenAPI 页面 |
| `RAG_ADMIN_USERNAME` | 本地管理员用户名 |
| `RAG_ADMIN_SESSION_TTL_SECONDS` | 管理会话有效期 |

管理会话使用 HMAC 签名的 HttpOnly Cookie，写请求要求 CSRF Token。生产环境会拒绝部分已知弱默认值，但这不代表部署时可以省略独立安全检查。

## 数据库

| 变量 | 本地用途 |
|---|---|
| `RAG_MYSQL_HOST` / `RAG_MYSQL_PORT` | MySQL 连接地址 |
| `RAG_MYSQL_DATABASE` | 应用数据库 |
| `RAG_MYSQL_USER` / `RAG_MYSQL_PASSWORD` | 应用账号 |
| `RAG_MYSQL_POOL_SIZE` / `RAG_MYSQL_MAX_OVERFLOW` | 异步连接池容量 |

初次启动或升级后执行：

```bash
uv run alembic upgrade head
```

## MinIO

| 变量 | 说明 |
|---|---|
| `RAG_MINIO_ENDPOINT` | `host:port` 形式，不包含 URL Scheme |
| `RAG_MINIO_SECURE` | 是否使用 TLS |
| `RAG_MINIO_BUCKET` | 原文件和处理产物的私有 Bucket |
| `RAG_MINIO_AUTO_CREATE_BUCKET` | 本地环境是否自动创建 Bucket |
| `RAG_DOCUMENT_MAX_UPLOAD_BYTES` | 单文档上传上限 |

生产环境建议预先创建 Bucket，关闭自动创建，并为应用凭据配置只能访问指定 Bucket 的策略。

## Qdrant

| 变量 | 说明 |
|---|---|
| `RAG_QDRANT_ENABLED` | 是否启用向量索引与检索 |
| `RAG_QDRANT_URL` | Qdrant HTTP 地址 |
| `RAG_QDRANT_API_KEY` | 非本地环境的 Qdrant 凭据 |
| `RAG_QDRANT_COLLECTION` | Dense/Sparse Collection 名称 |

更换 Embedding 模型、维度或 Revision 时，不要在原 Collection 中静默混用新旧向量。应建立新 Collection，重建索引，通过评测后再切换。

## OCR 与 DOC 转换

| 变量 | 说明 |
|---|---|
| `RAG_OCR_PROVIDER=rapidocr` | 启用本地 RapidOCR |
| `RAG_OCR_PROVIDER=disabled` | 保留待 OCR 标记，不将图片文字发布为 Chunk |
| `RAG_OCR_MIN_CONFIDENCE` | OCR 最低置信度 |
| `RAG_DOC_CONVERTER=disabled` | 不领取 DOC 转换任务 |
| `RAG_DOC_CONVERTER=http` | 通过认证网关调用隔离 LibreOffice 服务 |

DOC 转换服务属于高风险文档处理边界。不要将 LibreOffice 转换容器直接暴露到公共网络。

## Chunk 与检索

| 变量 | 说明 |
|---|---|
| `RAG_CHUNK_MAX_CHARS` | 目标 Chunk 最大字符数 |
| `RAG_CHUNK_OVERLAP_CHARS` | 超长块切分时的重叠 |
| `RAG_RETRIEVAL_MAX_CANDIDATES` | 二次校验前的最大候选数 |
| `RAG_RERANK_MIN_SCORE` | Rerank 后进入 LLM Evidence 的最低分数 |

Rerank 分数在不同 Provider 之间不可直接比较。`.env.example` 中的阈值只是本地起点，应使用实际文档和问题集校准。

## 模型 Provider 设置

Embedding、Rerank 和 LLM 支持两种配置来源：

1. 数据库尚无设置时，使用 `.env` 中的 `RAG_EMBEDDING_*`、`RAG_RERANK_*` 和 `RAG_LLM_*`。
2. 管理员在页面保存后，以 MySQL 中的设置为准。

页面可修改的是 Provider、Endpoint、模型和运行参数。MySQL、MinIO、Qdrant 地址和加密根密钥属于部署配置，不通过业务页面修改。

Endpoint 必须是完整路径，不是只到 `/v1` 的基础地址：

```text
https://provider.example/v1/embeddings
https://provider.example/v1/rerank
https://provider.example/v1/chat/completions
```

设置保存后，API 查询、Demo 问答和评测会在下一次操作读取新值；Indexing Worker 会在领取下一个任务时重新读取。

## 本地 Docker 端口

| 服务 | 默认端口 |
|---|---:|
| MySQL | 3307 |
| MinIO API | 9100 |
| MinIO Console | 9101 |
| Qdrant | 6333 |
| DOC Converter Gateway | 9200 |
| FastAPI | 8000 |

如需修改端口，同时检查 Docker Compose 端口映射和应用连接变量是否一致。
