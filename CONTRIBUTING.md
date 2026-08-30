# Contributing

感谢你关注 Permission-Aware Agentic RAG。本项目将权限隔离视为比召回效果更高优先级的系统不变式，涉及检索、Agent、Citation、缓存、日志或外部 Provider 的修改都需要明确证明不会扩大数据可见范围。

## 提交 Issue

在创建 Issue 前：

1. 搜索是否已经有相同问题。
2. 提供操作系统、Python、Docker 和相关 Provider 版本。
3. 使用 `testdocs/` 中的虚构样本或自己构造的脱敏数据复现。
4. 提供预期行为、实际行为和最小复现步骤。

安全漏洞不要提交公开 Issue，请阅读 [SECURITY.md](SECURITY.md)。

## 本地开发

```bash
cp .env.example .env
uv sync --dev
docker compose up -d mysql minio qdrant doc-converter doc-converter-gateway
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

根据需要启动 Ingestion Worker、Indexing Worker 和 Scheduler。不要在共享开发数据库中运行会批量删除数据的未经验证脚本。

## 代码与文档要求

- 保持模块边界清晰，业务模块不要绕过 Permission Service 直接构造“已授权”结果。
- 外部 Embedding、Rerank 和 LLM 调用通过现有 Provider/Gateway 抽象扩展，不在业务服务中直接绑定厂商 SDK。
- 新的 Agent 工具默认不允许，只有经过身份参数剔除、权限边界和只读语义审查后才能加入 Allowlist。
- 文档不记录个人本机路径、内部测试账号、真实 Endpoint 或内部实施流水账。
- 文档链接应使用仓库内相对路径，确保在 GitHub 上可以正常打开。
- 不要提交 `.env`、API Key、Cookie、数据库导出、企业文档或含真实 ACL 的样本。

## 数据库变更

修改 SQLAlchemy 模型时：

```bash
uv run alembic revision --autogenerate -m "describe change"
uv run alembic upgrade head
uv run alembic check
```

迁移应当可重复执行到同一最终 Schema，不依赖未提交的本地数据。涉及 ACL、文档状态或 active version 的迁移需要同时提供集成测试。

## 测试

每个 Pull Request 至少运行：

```bash
uv run pytest
```

修改涉及 MySQL、MinIO、Qdrant、OCR 或 DOC Converter 时，还应运行对应的集成测试。完整命令见 [`docs/TESTING.md`](docs/TESTING.md)。

权限敏感修改必须同时覆盖正向和反向场景：

- 授权用户能获得预期内容。
- 未授权用户不能看到目录名、文件名、Chunk、Evidence 或 Citation。
- 撤权、删除、移动和 active version 切换后的旧访问失效。
- 外部 Rerank/LLM 不会接收未授权正文。

## Pull Request 检查清单

- [ ] 变更范围单一，描述了问题、方案和权限影响。
- [ ] 添加或更新了自动化测试。
- [ ] 对应的集成测试已通过。
- [ ] SQLAlchemy 模型变更包含 Alembic 迁移。
- [ ] 用户可见行为、配置或部署方式变更已同步文档。
- [ ] 未添加凭据、真实企业数据、本机绝对路径或敏感日志。
- [ ] 已考虑权限失败时的 fail-closed 行为。

## 开发测试数据

新样本只能包含虚构或明确可公开的内容。为权限隔离测试设计唯一 canary 时，不要使用真实项目名、财务数字或员工信息。
