# 权限模型

## 范围

本项目使用简化的企业网盘权限模型：

- 每个知识库有一棵独立目录树。
- 读权限可授予用户或用户组。
- 父目录授权自动继承到子孙目录。
- 文档继承所属目录的权限。
- 不实现文件级 Grant、拒绝 ACL、复权限位或复杂组织架构。

这个模型适合用于研究和演示“带目录权限的 RAG”。接入真实网盘时，应将对方 ACL 语义明确映射到 Allowed Scope，不能默认两个权限模型等价。

## 领域实体

| 实体 | 用途 |
|---|---|
| Knowledge Base | 隔离一棵目录树、文档、向量和权限版本 |
| Folder | 授权单元，通过 Closure Table 表示祖先/子孙关系 |
| User | 问答时的身份主体 |
| Group | 用户集合，可以接收目录 Grant |
| Membership | 用户与用户组的成员关系 |
| Grant | 某个用户或组对某个目录的读授权 |
| Document | 位于一个非根目录中，不单独保存 ACL |

根目录是共享容器，不允许直接创建 Grant。这可以避免一次误操作让用户获得整个知识库的读权限。

## Allowed Scope

Allowed Scope 是用户在指定知识库中当前可读的目录 ID 集合。它不保存在 Demo Session 中，而是在每轮查询时实时计算。

概念上的计算过程：

```text
direct_subjects = {current_user} ∪ active_groups(current_user)
granted_roots = active_grants(knowledge_base, direct_subjects)
allowed_folders = descendants(granted_roots)
allowed_folders -= inactive_or_deleted_folders
```

计算时必须同时检查：

- 用户是否启用。
- 用户组是否启用。
- Grant、目录和知识库是否属于同一个知识库。
- 目录是否仍处于有效目录树中。

## 为什么 Chunk 不保存 ACL

用户、组成员和目录权限会高频变化。如果将 ACL 展开到每个 Chunk，任何权限变化都可能引发大规模向量改写，并且容易出现新旧 ACL 并存。

本项目只在 Chunk 和 Qdrant Payload 中保存稳定的 `folder_scope_id`：

- 检索前将 Allowed Scope 转为 `folder_scope_id MatchAny(...)` Filter。
- 候选返回后再以 MySQL 当前状态校验。
- 撤权时不需要等待重新 Embedding 或向量改写。

## 检索阶段的权限控制

### 1. Router 候选限定

Router 只能获取 Allowed Scope 内的目录名称和摘要。未授权目录不能出现在 Prompt、工具参数、SSE 事件或普通日志中。

### 2. Qdrant Filter

Dense 和 Sparse 检索必须使用完全相同的权限 Filter：

```text
knowledge_base_id == current_knowledge_base
AND folder_scope_id IN allowed_folder_ids
```

用户没有任何可读目录时直接返回空结果，不调用 Embedding 或 Qdrant。

### 3. MySQL 候选二次验证

Qdrant 候选不能直接进入 Rerank。应按文档和版本批量校验：

- `folder_scope_id` 仍在当前 Allowed Scope 内。
- 文档为 ACTIVE，未被删除。
- 候选版本等于 `active_version_id`。
- 解析和索引状态均为 READY。
- Embedding Provider、模型、维度与 Revision 与当前索引契约一致。

### 4. 外部数据出口

Rerank 和 LLM 都被视为外部数据出口。只能将通过二次验证的候选发送给 Rerank，只能将再次检查权限版本后的最小必要 Evidence 发送给 LLM。

## `permission_version`

下列操作与知识库 `permission_version` 递增处于同一数据库事务：

- 创建或撤销 Grant。
- 添加或移除用户组成员。
- 启用或停用用户/用户组。
- 改变目录树中会影响继承的关系。

查询记录起始权限版本，并在 Rerank 后、LLM Evidence 组装时、SSE Token 和 Citation 输出前重新检查。版本变化时应丢弃旧候选或中止输出，而不是继续使用旧 Evidence。

## Citation 再鉴权

Citation 是短期服务端记录，不直接暴露 MinIO Object Key。打开引用时会重新校验：

- Demo Session 仍有效，并且引用属于当前 Session 和用户。
- 用户仍为启用状态。
- 文档目录仍在当前 Allowed Scope 内。
- 文档仍为 ACTIVE，版本仍是 active version。
- 解析和索引状态仍允许读取。

失败时统一返回 404，避免通过 403/404 差异推测未授权文档是否存在。

## 安全不变式

任何修改都不应破坏以下断言：

1. 未授权目录名、文件名和正文不能进入 Router Prompt。
2. 未授权 Chunk 不能进入 Rerank 请求。
3. 未授权正文不能进入 LLM Evidence。
4. 权限变化后的进行中请求不能继续使用旧 Evidence。
5. 旧 Citation 在撤权、删除、移动或 active version 变化后不能打开。
6. 日志和审计表不保存问题正文、Evidence 正文或 Provider API Key。
7. 权限检查异常时 fail closed，不能降级为无 Filter 检索。
