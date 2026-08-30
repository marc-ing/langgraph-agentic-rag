from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from app.core.errors import DomainError
from app.modules.document.storage import ObjectStorageUnavailableError
from app.modules.retrieval.embedding import EmbeddingProviderError
from app.modules.retrieval.llm import LlmProviderError
from app.modules.retrieval.qdrant import VectorStoreUnavailableError
from app.modules.retrieval.rerank import RerankProviderError


ERROR_STATUS = {
    "ADMIN_AUTHENTICATION_FAILED": status.HTTP_401_UNAUTHORIZED,
    "ADMIN_SESSION_INVALID": status.HTTP_401_UNAUTHORIZED,
    "CSRF_VALIDATION_FAILED": status.HTTP_403_FORBIDDEN,
    "KNOWLEDGE_BASE_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "FOLDER_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "USER_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "GROUP_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "DOCUMENT_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "INGESTION_JOB_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "KNOWLEDGE_BASE_NAME_CONFLICT": status.HTTP_409_CONFLICT,
    "FOLDER_NAME_CONFLICT": status.HTTP_409_CONFLICT,
    "USERNAME_CONFLICT": status.HTTP_409_CONFLICT,
    "GROUP_NAME_CONFLICT": status.HTTP_409_CONFLICT,
    "DOCUMENT_NAME_CONFLICT": status.HTTP_409_CONFLICT,
    "RESOURCE_VERSION_CONFLICT": status.HTTP_409_CONFLICT,
    "FOLDER_NOT_EMPTY": status.HTTP_409_CONFLICT,
    "INGESTION_JOB_RETRY_NOT_ALLOWED": status.HTTP_409_CONFLICT,
    "CHANGE_EVENT_ID_CONFLICT": status.HTTP_409_CONFLICT,
    "PROVIDER_SETTINGS_VERSION_CONFLICT": status.HTTP_409_CONFLICT,
    "INVALID_CHANGE_EVENT": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "INVALID_PROVIDER_SETTINGS": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "ROOT_FOLDER_GRANT_FORBIDDEN": status.HTTP_403_FORBIDDEN,
    "ROOT_FOLDER_IMMUTABLE": status.HTTP_403_FORBIDDEN,
    "ROOT_FOLDER_UPLOAD_FORBIDDEN": status.HTTP_403_FORBIDDEN,
    "KNOWLEDGE_BASE_INACTIVE": status.HTTP_409_CONFLICT,
    "FOLDER_INACTIVE": status.HTTP_409_CONFLICT,
    "USER_INACTIVE": status.HTTP_409_CONFLICT,
    "GROUP_INACTIVE": status.HTTP_409_CONFLICT,
    "DOCUMENT_INACTIVE": status.HTTP_409_CONFLICT,
    "FOLDER_DEPTH_EXCEEDED": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "FOLDER_MOVE_CYCLE": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "UNSUPPORTED_DOCUMENT_TYPE": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "INVALID_DOCUMENT_UPLOAD": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "DOCUMENT_TOO_LARGE": status.HTTP_413_CONTENT_TOO_LARGE,
    "CHUNK_ARTIFACT_NOT_READY": status.HTTP_409_CONFLICT,
    "CHUNK_ARTIFACT_INVALID": status.HTTP_500_INTERNAL_SERVER_ERROR,
    "FOLDER_TREE_INVARIANT_ERROR": status.HTTP_500_INTERNAL_SERVER_ERROR,
    "PROVIDER_SETTINGS_ENCRYPTION_ERROR": status.HTTP_500_INTERNAL_SERVER_ERROR,
    "RETRIEVAL_UNAVAILABLE": status.HTTP_503_SERVICE_UNAVAILABLE,
    "INVALID_RETRIEVAL_QUERY": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "RESOURCE_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "DEMO_SESSION_UNAVAILABLE": status.HTTP_404_NOT_FOUND,
    "AGENT_UNAVAILABLE": status.HTTP_503_SERVICE_UNAVAILABLE,
    "PERMISSION_CHANGED": status.HTTP_409_CONFLICT,
    "AGENT_TOOL_DENIED": status.HTTP_403_FORBIDDEN,
}


ERROR_MESSAGES = {
    "ADMIN_AUTHENTICATION_FAILED": "管理员用户名或密码错误",
    "ADMIN_SESSION_INVALID": "管理员会话无效或已过期",
    "CSRF_VALIDATION_FAILED": "请求安全校验失败，请刷新页面后重试",
    "KNOWLEDGE_BASE_NOT_FOUND": "知识库不存在",
    "FOLDER_NOT_FOUND": "目录不存在",
    "USER_NOT_FOUND": "用户不存在",
    "GROUP_NOT_FOUND": "用户组不存在",
    "DOCUMENT_NOT_FOUND": "文档不存在",
    "INGESTION_JOB_NOT_FOUND": "处理任务不存在",
    "KNOWLEDGE_BASE_NAME_CONFLICT": "知识库名称已存在",
    "FOLDER_NAME_CONFLICT": "同级目录下已存在同名目录",
    "USERNAME_CONFLICT": "用户名已存在",
    "GROUP_NAME_CONFLICT": "用户组名称已存在",
    "DOCUMENT_NAME_CONFLICT": "当前目录下已存在同名文档，请上传新版本",
    "RESOURCE_VERSION_CONFLICT": "资源已被其他操作更新，请刷新后重试",
    "FOLDER_NOT_EMPTY": "目录非空；如需删除子目录和文档，请选择递归删除",
    "INGESTION_JOB_RETRY_NOT_ALLOWED": "当前任务状态不允许重试",
    "CHANGE_EVENT_ID_CONFLICT": "相同事件 ID 的内容不一致",
    "PROVIDER_SETTINGS_VERSION_CONFLICT": "模型服务设置已被其他操作更新，请刷新后重试",
    "INVALID_CHANGE_EVENT": "文件或权限事件格式无效",
    "INVALID_PROVIDER_SETTINGS": "模型服务设置无效，请检查 Provider、接口地址和模型参数",
    "ROOT_FOLDER_GRANT_FORBIDDEN": "根目录不允许直接授权",
    "ROOT_FOLDER_IMMUTABLE": "根目录不允许重命名、移动或删除",
    "ROOT_FOLDER_UPLOAD_FORBIDDEN": "根目录不允许直接上传文档，请先创建子目录",
    "KNOWLEDGE_BASE_INACTIVE": "知识库已停用",
    "FOLDER_INACTIVE": "目录不可用",
    "USER_INACTIVE": "用户已停用",
    "GROUP_INACTIVE": "用户组已停用",
    "DOCUMENT_INACTIVE": "文档已删除或不可用",
    "FOLDER_DEPTH_EXCEEDED": "目录最多支持五级",
    "FOLDER_MOVE_CYCLE": "不能将目录移动到自己的子目录",
    "UNSUPPORTED_DOCUMENT_TYPE": "暂仅支持 PDF、DOCX、DOC 和 Markdown 文件",
    "INVALID_DOCUMENT_UPLOAD": "文档内容或文件信息无效",
    "DOCUMENT_TOO_LARGE": "文档超过允许的上传大小",
    "CHUNK_ARTIFACT_NOT_READY": "文档 Chunk 尚未生成，请先运行解析 Worker",
    "CHUNK_ARTIFACT_INVALID": "Chunk 产物校验失败，请重新处理该文档",
    "FOLDER_TREE_INVARIANT_ERROR": "目录树数据异常",
    "PROVIDER_SETTINGS_ENCRYPTION_ERROR": "模型服务凭据无法解密，请检查服务端加密密钥",
    "RETRIEVAL_UNAVAILABLE": "检索服务尚未配置或暂时不可用",
    "INVALID_RETRIEVAL_QUERY": "检索问题或返回数量不合法",
    "RESOURCE_NOT_FOUND": "资源不存在或当前身份无权访问",
    "DEMO_SESSION_UNAVAILABLE": "问答会话不存在或已过期",
    "AGENT_UNAVAILABLE": "问答模型尚未配置或暂时不可用",
    "PERMISSION_CHANGED": "权限已变化，请重新提问",
    "AGENT_TOOL_DENIED": "Agent 工具调用被安全策略拒绝",
}


def install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def handle_domain_error(request: Request, exc: DomainError) -> JSONResponse:
        code = exc.code
        message = ERROR_MESSAGES.get(code, str(exc))
        return JSONResponse(
            status_code=ERROR_STATUS.get(code, status.HTTP_400_BAD_REQUEST),
            content={
                "error": {"code": code, "message": message},
                "request_id": getattr(request.state, "request_id", None),
            },
        )

    @app.exception_handler(ObjectStorageUnavailableError)
    async def handle_object_storage_error(
        request: Request,
        _: ObjectStorageUnavailableError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "error": {
                    "code": "OBJECT_STORAGE_UNAVAILABLE",
                    "message": "对象存储暂时不可用，请稍后重试",
                },
                "request_id": getattr(request.state, "request_id", None),
            },
        )

    @app.exception_handler(VectorStoreUnavailableError)
    @app.exception_handler(EmbeddingProviderError)
    @app.exception_handler(RerankProviderError)
    @app.exception_handler(LlmProviderError)
    async def handle_retrieval_dependency_error(
        request: Request,
        _: Exception,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "error": {
                    "code": "RETRIEVAL_DEPENDENCY_UNAVAILABLE",
                    "message": "Embedding、检索、Rerank 或 LLM 服务暂时不可用，请稍后重试",
                },
                "request_id": getattr(request.state, "request_id", None),
            },
        )
