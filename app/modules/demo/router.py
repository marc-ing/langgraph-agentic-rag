import json
from html import escape
from tempfile import SpooledTemporaryFile
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from app.modules.admin.schemas import ApiResponse
from app.modules.demo.schemas import DemoMessageCreate, DemoSessionCreate


router = APIRouter(prefix="/demo")


MARKDOWN_CONTENT_TYPES = {"text/markdown", "text/plain"}


def envelope(request: Request, data) -> ApiResponse:
    return ApiResponse(data=data, request_id=request.state.request_id)


def event(name: str, data: dict) -> bytes:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {name}\ndata: {payload}\n\n".encode("utf-8")


@router.get("/users", response_model=ApiResponse)
async def demo_users(request: Request) -> ApiResponse:
    return envelope(request, {"items": await request.app.state.demo_service.list_users()})


@router.get("/knowledge-bases", response_model=ApiResponse)
async def demo_knowledge_bases(request: Request) -> ApiResponse:
    return envelope(
        request,
        {"items": await request.app.state.demo_service.list_knowledge_bases()},
    )


@router.post("/sessions", response_model=ApiResponse, status_code=201)
async def create_demo_session(
    payload: DemoSessionCreate,
    request: Request,
) -> ApiResponse:
    result = await request.app.state.demo_service.create_session(
        knowledge_base_id=payload.knowledge_base_id,
        user_id=payload.user_id,
    )
    return envelope(
        request,
        {
            "session_id": result.session_id,
            "knowledge_base": {
                "id": result.knowledge_base_id,
                "name": result.knowledge_base_name,
            },
            "user": {
                "id": result.user_id,
                "display_name": result.user_display_name,
            },
            "permission_version": result.permission_version,
            "expires_at": result.expires_at,
        },
    )


@router.delete("/sessions/{session_id}", response_model=ApiResponse)
async def close_demo_session(session_id: str, request: Request) -> ApiResponse:
    changed = await request.app.state.demo_service.close_session(session_id=session_id)
    return envelope(request, {"closed": True, "changed": changed})


@router.get("/sessions/{session_id}/folders", response_model=ApiResponse)
async def demo_folders(session_id: str, request: Request) -> ApiResponse:
    return envelope(
        request,
        await request.app.state.demo_service.visible_folders(session_id=session_id),
    )


@router.post("/sessions/{session_id}/messages")
async def send_demo_message(
    session_id: str,
    payload: DemoMessageCreate,
    request: Request,
) -> StreamingResponse:
    result = await request.app.state.demo_service.answer(
        session_id=session_id,
        question=payload.question,
        request_id=request.state.request_id,
    )

    async def stream():
        yield event(
            "meta",
            {
                "request_id": request.state.request_id,
                "message_id": result.message_id,
                "permission_version": result.answer.permission_version,
                "llm_model": result.answer.llm_model,
                "retrieval_mode": result.answer.retrieval_mode,
            },
        )
        try:
            await request.app.state.demo_service.assert_permission_version(
                session_id=session_id,
                expected_permission_version=result.answer.permission_version,
            )
            yield event(
                "route",
                {
                    "visible_scopes": [
                        {"id": item.folder_id, "name": item.name}
                        for item in result.answer.routed_scopes
                    ]
                },
            )
            for offset in range(0, len(result.answer.answer), 16):
                await request.app.state.demo_service.assert_permission_version(
                    session_id=session_id,
                    expected_permission_version=result.answer.permission_version,
                )
                yield event(
                    "token",
                    {"text": result.answer.answer[offset : offset + 16]},
                )
            for citation in result.citations:
                await request.app.state.demo_service.citation(
                    session_id=session_id,
                    citation_id=citation.citation_id,
                )
                yield event(
                    "citation",
                    {
                        "citation_id": citation.citation_id,
                        "label": citation.label,
                        "location": citation.location,
                    },
                )
            yield event(
                "done",
                {
                    "finish_reason": "refused" if result.answer.refused else "stop",
                    "latency_ms": result.latency_ms,
                },
            )
        except Exception as exc:
            code = getattr(exc, "code", "STREAM_INTERRUPTED")
            message = (
                "权限已变化，请重新提问"
                if code == "PERMISSION_CHANGED"
                else "回答输出已安全中止"
            )
            yield event("error", {"code": code, "message": message})

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/sessions/{session_id}/citations/{citation_id}",
    response_model=ApiResponse,
)
async def citation_metadata(
    session_id: str,
    citation_id: str,
    request: Request,
) -> ApiResponse:
    citation = await request.app.state.demo_service.citation(
        session_id=session_id,
        citation_id=citation_id,
    )
    return envelope(
        request,
        {
            "citation_id": citation.citation_id,
            "label": citation.label,
            "document_id": citation.document_id,
            "document_name": citation.document_name,
            "version_number": citation.version_number,
            "location": citation.location,
        },
    )


@router.get("/sessions/{session_id}/citations/{citation_id}/content")
async def citation_file_content(
    session_id: str,
    citation_id: str,
    request: Request,
) -> StreamingResponse:
    content = await request.app.state.demo_service.citation_content(
        session_id=session_id,
        citation_id=citation_id,
    )
    spool = await download_citation_object(request, content)

    async def body():
        while chunk := spool.read(1024 * 1024):
            yield chunk

    encoded_name = quote(content.filename, safe="")
    return StreamingResponse(
        body(),
        media_type=content.content_type,
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{encoded_name}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
        background=BackgroundTask(spool.close),
    )


@router.get("/sessions/{session_id}/citations/{citation_id}/view")
async def citation_location_view(
    session_id: str,
    citation_id: str,
    request: Request,
) -> Response:
    """Open an authorized citation at its source line or PDF page."""

    content = await request.app.state.demo_service.citation_content(
        session_id=session_id,
        citation_id=citation_id,
    )
    raw_url = str(
        request.url_for(
            "citation_file_content",
            session_id=session_id,
            citation_id=citation_id,
        )
    )
    location = content.citation.location
    filename = content.filename.lower()
    is_markdown = (
        content.content_type.split(";", 1)[0].strip().lower()
        in MARKDOWN_CONTENT_TYPES
        or filename.endswith((".md", ".markdown", ".txt"))
    )
    if not is_markdown:
        page_number = location.get("page_number")
        fragment = f"#page={page_number}" if isinstance(page_number, int) else ""
        return RedirectResponse(f"{raw_url}{fragment}", status_code=303)

    if content.size_bytes > request.app.state.settings.chunk_preview_max_bytes:
        return HTMLResponse(
            render_large_citation_notice(content, raw_url),
            headers={"Cache-Control": "private, no-store"},
        )

    spool = await download_citation_object(request, content)
    try:
        source = spool.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        return RedirectResponse(raw_url, status_code=303)
    finally:
        spool.close()
    return HTMLResponse(
        render_markdown_citation_view(content, source, raw_url),
        headers={"Cache-Control": "private, no-store"},
    )


async def download_citation_object(request: Request, content):
    spool = SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b")
    try:
        downloaded = await request.app.state.object_storage.download_object(
            object_key=content.storage_object_key,
            destination=spool,
        )
        if downloaded.size != content.size_bytes:
            from app.modules.document.storage import ObjectStorageUnavailableError

            raise ObjectStorageUnavailableError("Citation object size mismatch")
        spool.seek(0)
        return spool
    except Exception:
        spool.close()
        raise


def render_markdown_citation_view(content, source: str, raw_url: str) -> str:
    location = content.citation.location
    line_start = location.get("line_start")
    line_end = location.get("line_end") or line_start
    lines = source.splitlines() or [""]
    if not isinstance(line_start, int) or line_start < 1 or line_start > len(lines):
        line_start = None
        line_end = None
    elif not isinstance(line_end, int) or line_end < line_start:
        line_end = line_start
    else:
        line_end = min(line_end, len(lines))

    rendered_lines = []
    for line_number, line in enumerate(lines, start=1):
        cited = (
            line_start is not None
            and line_end is not None
            and line_start <= line_number <= line_end
        )
        classes = "source-line cited-line" if cited else "source-line"
        rendered_lines.append(
            f'<div class="{classes}" id="L{line_number}">'
            f'<a class="line-number" href="#L{line_number}" '
            f'aria-label="第 {line_number} 行">{line_number}</a>'
            f'<code>{escape(line)}</code></div>'
        )
    target = (
        f"第 {line_start}-{line_end} 行"
        if line_start is not None and line_end is not None
        else "正文"
    )
    heading = " / ".join(location.get("heading_path") or [])
    subtitle = f"{target}{' · ' + heading if heading else ''}"
    return citation_page(
        title=content.filename,
        subtitle=subtitle,
        raw_url=raw_url,
        body="".join(rendered_lines),
    )


def render_large_citation_notice(content, raw_url: str) -> str:
    return citation_page(
        title=content.filename,
        subtitle="文件超过安全预览上限，请打开原始文件。",
        raw_url=raw_url,
        body='<p class="empty-notice">无法生成带行号的在线预览。</p>',
    )


def citation_page(*, title: str, subtitle: str, raw_url: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>{escape(title)} · 引用定位</title>
    <link rel="stylesheet" href="/static/citation-view.css" />
  </head>
  <body>
    <header class="viewer-header">
      <div><span>权限校验通过</span><h1>{escape(title)}</h1><p>{escape(subtitle)}</p></div>
      <a class="raw-link" href="{escape(raw_url, quote=True)}">打开原始文件</a>
    </header>
    <main class="source-view" aria-label="带行号的引用源文">{body}</main>
  </body>
</html>"""
