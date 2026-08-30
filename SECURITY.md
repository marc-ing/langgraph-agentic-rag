# Security Policy

Permission-Aware Agentic RAG 处理文档内容、目录 ACL 和外部模型凭据。权限绕过、未授权文档泄漏、凭据暴露和高风险文档转换逃逸都应被视为安全问题。

## 报告漏洞

请优先使用 GitHub 仓库的 **Security → Report a vulnerability** 创建私密 Security Advisory。

请不要在公开 Issue、Discussion、Pull Request 或演示环境中披露：

- 可复现的越权访问步骤。
- API Key、Cookie、密码、加密根密钥或其他凭据。
- 真实企业文档、文件名、目录名或 ACL 数据。
- 尚未修复的 DOC/LibreOffice 转换器逃逸或任意代码执行细节。

有效报告建议包含：

1. 受影响的模块和代码版本。
2. 预期行为与实际行为。
3. 使用虚构数据的最小复现方法。
4. 影响评估，例如是否可以读取未授权 Chunk、Citation 或 Provider 凭据。
5. 可行的修复或缓解建议（如有）。

## 支持范围

安全修复以仓库最新代码为主。部署者应自行维护依赖更新、镜像补丁、TLS、密钥轮换、备份恢复和基础设施访问控制。

## 安全假设

以下假设是系统安全边界的一部分：

- 管理员是可信的控制面操作者。
- MySQL 是 ACL、文档状态和 active version 的事实源。
- MinIO Bucket 不对终端用户公开，用户只通过已鉴权的 API 访问引用内容。
- Qdrant 不能被用户直接查询，并且 Qdrant Payload 不被当作最终权限事实。
- 外部 Embedding、Rerank 和 LLM Provider 必须符合部署组织的数据分级和合规要求。
- Demo 页的身份切换只用于演示，不是生产身份认证。

## 安全不变式

- Qdrant 检索必须同时包含知识库和 Allowed Scope Filter。
- Qdrant 候选必须在进入外部 Rerank 前通过 MySQL 二次验权。
- LLM 只能接收通过权限校验的最小必要 Evidence。
- 权限检查出错时必须 fail closed，不得降级为无 Filter 检索。
- 每个 Citation 打开时都必须重新检查用户、目录、文档和 active version。
- 过程中 `permission_version` 变化时不得继续输出旧 Evidence 对应的 Token 或 Citation。
- 普通日志和审计记录不得保存 API Key、问题正文或 Evidence 正文。

更完整的权限检查点见 [`docs/PERMISSION_MODEL.md`](docs/PERMISSION_MODEL.md)。

## 生产部署检查清单

- [ ] 替换 `.env.example` 中的所有开发凭据。
- [ ] 使用独立 Secret Manager 保管 Session Secret、Provider 加密根密钥和外部 API Key。
- [ ] 为 API、MySQL、MinIO、Qdrant 和内部服务配置 TLS 与网络隔离。
- [ ] 禁止从公网直接访问 MinIO、Qdrant 和 DOC Converter。
- [ ] 使用企业 SSO/OIDC 替换 Demo 身份切换。
- [ ] 对所有外部 Provider 实施出站允许列表和数据合规审查。
- [ ] 为管理操作、ACL 变更、Provider 配置和删除操作配置审计监控。
- [ ] 按真实数据量完成容量、并发、撤权延迟和故障注入测试。
- [ ] 对 Docker 镜像、Python 依赖和操作系统进行持续漏洞扫描。
- [ ] 配置数据库、MinIO 和 Qdrant 备份及恢复演练。

## 已知演示边界

- `/demo` 允许快速选择演示用户，任何能访问该页面的人都可以切换身份。
- 管理认证是单个本地管理员账号，不提供 MFA、SSO 或细粒度管理角色。
- Docker Compose 优先服务本地开发，不等价于生产网络和容器安全基线。
- 项目没有实现文件级 ACL、拒绝 ACL 或完整的组织架构映射。
