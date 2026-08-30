from __future__ import annotations

import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import signal
import socketserver
import stat
import subprocess
from tempfile import TemporaryDirectory


COMPOUND_FILE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")
COMPOUND_FILE_HEADER_BYTES = 512
COMPOUND_FILE_BYTE_ORDER = b"\xfe\xff"
COMPOUND_FILE_SECTOR_SHIFTS = {b"\x09\x00", b"\x0c\x00"}
DOCX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
CONVERT_PATH = "/v1/convert/doc-to-docx"


class ConversionFailure(RuntimeError):
    pass


def _positive_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if value <= 0:
        raise RuntimeError(f"{name} must be positive")
    return value


MAX_INPUT_BYTES = _positive_int("DOC_CONVERTER_MAX_INPUT_BYTES", 100 * 1024 * 1024)
MAX_OUTPUT_BYTES = _positive_int("DOC_CONVERTER_MAX_OUTPUT_BYTES", 200 * 1024 * 1024)
TIMEOUT_SECONDS = _positive_int("DOC_CONVERTER_TIMEOUT_SECONDS", 30)
PORT = _positive_int("DOC_CONVERTER_PORT", 8080)
SOCKET_PATH = os.getenv("DOC_CONVERTER_SOCKET", "")
AUTH_TOKEN = os.getenv("DOC_CONVERTER_TOKEN", "")
if len(AUTH_TOKEN) < 16:
    raise RuntimeError("DOC_CONVERTER_TOKEN must contain at least 16 characters")


def _validate_doc(content: bytes) -> None:
    if len(content) < COMPOUND_FILE_HEADER_BYTES:
        raise ConversionFailure("source is not a complete OLE compound file")
    if content[:8] != COMPOUND_FILE_MAGIC:
        raise ConversionFailure("source does not have an OLE compound-file signature")
    if content[28:30] != COMPOUND_FILE_BYTE_ORDER:
        raise ConversionFailure("source compound-file byte order is invalid")
    if content[30:32] not in COMPOUND_FILE_SECTOR_SHIFTS:
        raise ConversionFailure("source compound-file sector size is invalid")


def _macro_security_profile(profile: Path) -> None:
    user = profile / "user"
    user.mkdir(parents=True, mode=0o700)
    (user / "registrymodifications.xcu").write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>
  </item>
</oor:items>
""",
        encoding="utf-8",
    )


def _terminate_process_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    process.wait()


def convert_doc(content: bytes) -> bytes:
    _validate_doc(content)
    with TemporaryDirectory(prefix="doc-convert-", dir="/work") as temporary:
        root = Path(temporary)
        source = root / "source.doc"
        output = root / "output"
        profile = root / "profile"
        runtime_tmp = root / "tmp"
        output.mkdir(mode=0o700)
        runtime_tmp.mkdir(mode=0o700)
        _macro_security_profile(profile)
        source.write_bytes(content)

        profile_uri = profile.resolve().as_uri()
        command = [
            "/usr/bin/soffice",
            "--headless",
            "--nologo",
            "--nodefault",
            "--nolockcheck",
            "--norestore",
            "--nofirststartwizard",
            f"-env:UserInstallation={profile_uri}",
            "--infilter=MS Word 97",
            "--convert-to",
            "docx:Office Open XML Text",
            "--outdir",
            str(output),
            str(source),
        ]
        environment = {
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PATH": "/usr/bin:/bin",
            "SAL_USE_VCLPLUGIN": "svp",
            "TMPDIR": str(runtime_tmp),
        }
        process = subprocess.Popen(
            command,
            cwd=root,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as exc:
            _terminate_process_group(process)
            raise ConversionFailure("LibreOffice conversion timed out") from exc
        if process.returncode != 0:
            detail = (stderr or stdout).decode("utf-8", errors="replace")[:500]
            raise ConversionFailure(
                f"LibreOffice conversion failed with exit {process.returncode}: {detail}"
            )

        converted = output / "source.docx"
        if not converted.is_file() or converted.is_symlink():
            raise ConversionFailure("LibreOffice did not produce a regular DOCX file")
        size = converted.stat().st_size
        if size <= 0:
            raise ConversionFailure("LibreOffice produced an empty DOCX file")
        if size > MAX_OUTPUT_BYTES:
            raise ConversionFailure("converted DOCX exceeds the output size limit")
        return converted.read_bytes()


class ConverterHandler(BaseHTTPRequestHandler):
    server_version = "PermissionRagDocConverter/1"

    def log_message(self, format: str, *args) -> None:
        remote = (
            self.client_address[0]
            if isinstance(self.client_address, tuple) and self.client_address
            else "local-socket"
        )
        print(
            json.dumps(
                {
                    "remote": remote,
                    "message": format % args,
                },
                separators=(",", ":"),
            ),
            flush=True,
        )

    def _json(self, status: HTTPStatus, payload: dict[str, object]) -> None:
        content = json.dumps(payload, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)

    def _authorized(self) -> bool:
        expected = f"Bearer {AUTH_TOKEN}"
        provided = self.headers.get("Authorization", "")
        return hmac.compare_digest(provided, expected)

    def do_GET(self) -> None:
        if self.path != "/health":
            self._json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return
        self._json(
            HTTPStatus.OK,
            {"status": "ok", "converter": "libreoffice-docx"},
        )

    def do_POST(self) -> None:
        if self.path != CONVERT_PATH:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return
        if not self._authorized():
            self._json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return
        if self.headers.get_content_type() != "application/msword":
            self._json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                {"error": "application_msword_required"},
            )
            return
        if self.headers.get("Transfer-Encoding"):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "chunked_body_forbidden"})
            return
        try:
            content_length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._json(HTTPStatus.LENGTH_REQUIRED, {"error": "content_length_required"})
            return
        if content_length <= 0:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "empty_document"})
            return
        if content_length > MAX_INPUT_BYTES:
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "input_too_large"})
            return
        content = self.rfile.read(content_length)
        if len(content) != content_length:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "incomplete_body"})
            return
        try:
            converted = convert_doc(content)
        except ConversionFailure as exc:
            self._json(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {"error": "conversion_failed", "message": str(exc)},
            )
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", DOCX_CONTENT_TYPE)
        self.send_header("Content-Length", str(len(converted)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Converter", "libreoffice-docx")
        self.end_headers()
        self.wfile.write(converted)


class UnixHTTPServer(socketserver.UnixStreamServer):
    allow_reuse_address = True
    server_name = "localhost"
    server_port = 0


def _remove_stale_socket(path: Path) -> None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(mode):
        raise RuntimeError("DOC_CONVERTER_SOCKET points to a non-socket file")
    path.unlink()


def main() -> None:
    socket_file: Path | None = None
    if SOCKET_PATH:
        socket_file = Path(SOCKET_PATH)
        if not socket_file.is_absolute():
            raise RuntimeError("DOC_CONVERTER_SOCKET must be an absolute path")
        socket_file.parent.mkdir(parents=True, exist_ok=True)
        _remove_stale_socket(socket_file)
        server = UnixHTTPServer(str(socket_file), ConverterHandler)
        socket_file.chmod(0o660)
        listener = {"socket": str(socket_file)}
    else:
        server = HTTPServer(("0.0.0.0", PORT), ConverterHandler)
        listener = {"port": PORT}
    print(json.dumps({"status": "started", **listener}), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        if socket_file is not None:
            _remove_stale_socket(socket_file)


if __name__ == "__main__":
    main()
