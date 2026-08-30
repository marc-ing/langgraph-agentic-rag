# 系统架构

## 设计目标

Permission-Aware Agentic RAG 将企业目录权限引入 RAG 的每个数据出口。系统的首要目标不是“召回尽可能多的文档”，而是“只在当前用户可读的逻辑知识视图中召回”。

设计遵循以下原则：

- MySQL 是身份、ACL、目录树、文档状态和 active version 的事实源。
- Qdrant 负责高效缩小候选集，不作为最终授权决策者。
- MinIO 中的原文件和中间产物为私有对象，不直接暴露给演示用户。
- Agent 只负责有界路由和只读工具编排，不能修改身份或 ACL。
- 未授权正文在进入外部 Rerank 或 LLM 前必须被剔除。
- 删除、移动和撤权先使逻辑读取失效，对象与向量的物理清理可延后。

## 组件视图

```mermaid
flowchart LR
    Admin[管理员] --> Web[管理台]
    User[演示用户] --> Demo[问答演示页]
    Web --> API[FastAPI]
    Demo --> API

    API --> MySQL[(MySQL)]
    API --> MinIO[(MinIO)]
    API --> Qdrant[(Qdrant)]

    Ingest[Ingestion Worker] --> MySQL
    Ingest --> MinIO
    Ingest --> OCR[RapidOCR]
    Ingest --> Converter[隔离 DOC Converter]

    Index[Indexing Worker] --> MySQL
    Index --> MinIO
    Index --> Qdrant
    Index --> Embed[Embedding Provider]

    API --> Rerank[Rerank Provider]
    API --> LLM[LLM Provider]

    Scheduler[Scheduler] --> MySQL
    Scheduler --> Qdrant
```

## 数据责任

| 组件 | 保存内容 | 权限责任 |
|---|---|---|
| MySQL | 用户、组、目录、Grant、Closure Table、文档、版本、任务、审计、Provider 设置 | 最终事实源，计算 Allowed Scope 并二次验证候选 |
| MinIO | 原文件、统一文档 JSON、提取图片、Chunk 产物 | 只通过已鉴权的应用服务访问 |
| Qdrant | Dense/Sparse 向量、Chunk 文本、溯源和 `folder_scope_id` | 通过 Filter 执行第一层 Security Trimming，不保存 ACL 主体 |
| 外部 Provider | 单次请求所需的最小化文本 | 只能接收已通过权限校验的内容 |

## 文档入库流程

```mermaid
sequenceDiagram
    participant A as Admin API
    participant DB as MySQL
    participant S as MinIO
    participant W as Ingestion Worker
    participant I as Indexing Worker
    participant V as Qdrant

    A->>S: 上传原文件
    A->>DB: 创建 Document Version + INGEST Job
    W->>DB: 领取租约
    W->>S: 下载原文件
    W->>W: 格式解析 / 图片提取 / OCR / Chunk
    W->>S: 写入统一文档与 Chunk 产物
    W->>DB: 提交解析元数据 + INDEX Job
    I->>S: 读取并校验 Chunk 产物
    I->>I: Embedding + Sparse Encoding
    I->>V: 幂等 Upsert
    I->>DB: 发布 active version
```

### 格式路由

| 格式 | 处理方式 |
|---|---|
| Markdown | 按标题、段落、列表、引用和代码块解析，保留源行号 |
| DOCX | 直接解析 OOXML，提取标题、段落、表格和内嵌图片 |
| PDF | 按页提取文本与坐标，检测扫描页并对需要的图像执行 OCR |
| DOC | 通过无网络、非 root、受限的 LibreOffice 服务转为 DOCX，然后复用 DOCX 链路 |

## 问答流程

```mermaid
sequenceDiagram
    participant U as User
    participant A as Agent/API
    participant DB as MySQL
    participant V as Qdrant
    participant R as Rerank
    participant L as LLM

    U->>A: 选择身份并提问
    A->>DB: 计算 Allowed Scope + permission_version
    A->>A: 仅在 Allowed Scope 中路由
    A->>V: Dense/Sparse 检索 + 目录 Filter
    V-->>A: 候选 Chunk
    A->>DB: 校验目录、文档、active version 和索引状态
    A->>R: 仅发送授权候选
    R-->>A: 重排结果
    A->>DB: 再检查 permission_version
    A->>L: 最小化 Evidence
    L-->>A: 流式答案
    A->>DB: 输出 Token/Citation 前检查权限版本
    A-->>U: SSE 答案与 Citation
```

证据不足或用户没有任何可读目录时，系统使用安全拒答，不会为了生成答案而扩大检索范围。

## 版本与生命周期

- `current_version_number` 表示最新上传的序号。
- `active_version_id` 表示当前允许检索和引用的版本。
- 新版本在解析或索引失败时不会覆盖旧 active version。
- 文档移动时先退出检索，然后在新 `folder_scope_id` 下重新处理和发布。
- 删除时先在 MySQL 中使文档不可见，再通过幂等任务清理 MinIO 对象与 Qdrant Point。

## 后台任务与容错

`ingestion_jobs` 是 MySQL 持久队列。Worker 使用 `FOR UPDATE SKIP LOCKED` 领取任务，通过租约防止多实例重复提交，并在临时错误时指数退避。Scheduler 负责：

- 回收过期租约。
- 关闭过期 Demo Session。
- 清理过期 Citation 和审计记录。
- 对账 active version 与 Qdrant Point 数量。

## 部署边界

仓库中的 Docker Compose 用于本地开发和功能验证。生产化部署需要另行补充高可用数据库、对象存储备份、Qdrant 容量与副本、企业身份接入、TLS、密钥管理、出站网络策略和安全评审。
