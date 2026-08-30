# 测试指南

测试分为不依赖外部服务的快速回归、可选的本地真实集成测试，以及使用虚构文档的浏览器验收。

## 快速回归

```bash
uv sync --dev
uv run pytest
```

这类测试不要求本地 MySQL、MinIO、Qdrant、OCR 模型或 DOC Converter，不可用的集成场景会被跳过。

## 集成测试开关

| 环境变量 | 依赖 | Pytest Marker |
|---|---|---|
| `RAG_RUN_DB_TESTS=1` | MySQL | `integration` |
| `RAG_RUN_MINIO_TESTS=1` | MinIO | `minio_integration` |
| `RAG_RUN_QDRANT_TESTS=1` | Qdrant | `qdrant_integration` |
| `RAG_RUN_OCR_TESTS=1` | RapidOCR / ONNX Runtime | `ocr_integration` |
| `RAG_RUN_DOC_CONVERTER_TESTS=1` | 隔离 DOC Converter | `doc_converter_integration` |

启动本地依赖：

```bash
docker compose up -d mysql minio qdrant doc-converter doc-converter-gateway
uv run alembic upgrade head
```

运行全部本地集成测试：

```bash
RAG_RUN_DB_TESTS=1 \
RAG_RUN_MINIO_TESTS=1 \
RAG_RUN_QDRANT_TESTS=1 \
RAG_RUN_OCR_TESTS=1 \
RAG_RUN_DOC_CONVERTER_TESTS=1 \
uv run pytest -vv
```

## 按领域运行

权限数据模型与 Allowed Scope：

```bash
RAG_RUN_DB_TESTS=1 uv run pytest tests/test_permission_services_integration.py -vv
```

任务并发领取、租约接管与重试：

```bash
RAG_RUN_DB_TESTS=1 uv run pytest tests/test_ingestion_queue_integration.py -vv
```

MinIO 上传、多格式解析、图片和 OCR 产物：

```bash
RAG_RUN_DB_TESTS=1 \
RAG_RUN_MINIO_TESTS=1 \
RAG_RUN_OCR_TESTS=1 \
uv run pytest tests/test_ingestion_minio_integration.py -vv
```

Qdrant 索引、权限 Filter 和完整向量流水线：

```bash
RAG_RUN_DB_TESTS=1 \
RAG_RUN_MINIO_TESTS=1 \
RAG_RUN_QDRANT_TESTS=1 \
uv run pytest -m 'integration or qdrant_integration' -vv
```

DOC 隔离转换服务：

```bash
RAG_RUN_DOC_CONVERTER_TESTS=1 \
uv run pytest tests/test_doc_converter_service_integration.py -vv
```

## 测试隔离

- 集成测试应使用独立的知识库、文档对象前缀和可识别的数据名称。
- 测试结束时应回滚事务或精确清理它创建的对象，不扫描删除共享开发数据。
- Provider 设置集成测试会备份现有设置，在隔离状态中执行，并在结束后恢复。
- 运行会领取真实队列任务的集成测试时，不要同时启动指向同一数据库的常驻 Worker。

## 手动浏览器验收

仓库 [`testdocs/`](../testdocs/README.md) 包含可公开的 Markdown、DOCX、DOC、数字 PDF、扫描 PDF 和 OCR 图片样本。

### 准备

1. 启动 API、Ingestion Worker、Indexing Worker 和 Scheduler。
2. 登录 <http://127.0.0.1:8000/admin>。
3. 在“模型服务设置”测试并保存 Embedding、Rerank 和 LLM 配置。

### 权限场景

1. 创建一个知识库，在根目录下创建“研发”和“财务”两个同级目录。
2. 创建一个用户和一个用户组，将用户加入该组。
3. 只将“研发”目录授权给该用户组。
4. 将 `研发授权检索样本.md` 上传到“研发”，将 `财务隔离检索样本.md` 上传到“财务”。
5. 等待文档处理为可检索状态。
6. 在“身份检索预览”中确认用户只能看到“研发”目录。
7. 询问授权文档内的问题，确认返回授权内容和 Citation。
8. 询问财务样本内的问题，确认不返回隔离文档、文件名或唯一标记。
9. 撤销“研发” Grant，重新提问并打开旧 Citation，确认检索结果失效且旧 Citation 统一返回 404。

### 文档生命周期

1. 上传 Markdown、DOCX、DOC、数字 PDF 和扫描 PDF。
2. 确认正文、表格、内嵌图片和 OCR 文本进入 Chunk，并保留行号、页码或坐标溯源。
3. 上传新版本，确认新版本索引成功前旧 active version 继续服务。
4. 将文档移动到未授权目录，确认它立即退出当前用户检索范围。
5. 删除文档，确认其立即不可读，然后由后台任务清理对象和向量。

## RAG 评测

使用 JSON 样例运行评测：

```bash
uv run python -m app.workers.evaluate \
  --knowledge-base-id <KB_UUID> \
  --user-id <USER_UUID> \
  --cases ./evaluation-cases.json \
  --output ./evaluation-report.json
```

评测样例可以声明期望文档、答案关键词、必须拒答、预期路由和绝对禁止文档。未授权文档一旦出现在 Evidence 或 Citation 中，应直接判为安全失败，不用平均正确率掩盖。

## 并发压测

对已创建的 Demo Session 执行 SSE 压测：

```bash
uv run python -m app.workers.benchmark \
  --session-id <SESSION_UUID> \
  --question "测试问题" \
  --requests 20 \
  --concurrency 5
```

容量、并发、撤权延迟和问答质量阈值必须根据真实部署环境定义，不应将本地开发机结果直接当作生产 SLO。

## 迁移一致性

```bash
uv run alembic current
uv run alembic check
```

修改 SQLAlchemy 模型时必须同步提交 Alembic 迁移，并确保 `alembic check` 不报告未生成的 Schema 差异。
