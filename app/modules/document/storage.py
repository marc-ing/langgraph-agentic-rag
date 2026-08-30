import asyncio
from dataclasses import dataclass
from typing import BinaryIO, Protocol

from minio import Minio
from minio.error import S3Error

from app.core.config import Settings


class ObjectStorageUnavailableError(RuntimeError):
    """Raised when MinIO cannot satisfy a storage operation."""


@dataclass(frozen=True)
class StoredObject:
    bucket: str
    object_key: str
    etag: str | None
    version_id: str | None


@dataclass(frozen=True)
class ObjectStat:
    bucket: str
    object_key: str
    size: int
    content_type: str | None
    etag: str | None


@dataclass(frozen=True)
class DownloadedObject:
    bucket: str
    object_key: str
    size: int


class ObjectStorage(Protocol):
    bucket: str

    async def initialize(self) -> None: ...

    async def ping(self) -> None: ...

    async def put_object(
        self,
        *,
        object_key: str,
        data: BinaryIO,
        length: int,
        content_type: str,
        metadata: dict[str, str] | None = None,
    ) -> StoredObject: ...

    async def remove_object(self, *, object_key: str) -> None: ...

    async def stat_object(self, *, object_key: str) -> ObjectStat: ...

    async def download_object(
        self,
        *,
        object_key: str,
        destination: BinaryIO,
    ) -> DownloadedObject: ...


class MinioObjectStorage:
    def __init__(self, settings: Settings, client: Minio | None = None) -> None:
        self.bucket = settings.minio_bucket
        self._region = settings.minio_region
        self._auto_create_bucket = settings.minio_auto_create_bucket
        self._client = client or Minio(
            endpoint=settings.minio_endpoint,
            access_key=settings.minio_access_key,
            secret_key=settings.minio_secret_key.get_secret_value(),
            secure=settings.minio_secure,
            region=settings.minio_region,
        )
        self._initialization_lock = asyncio.Lock()
        self._initialized = False

    async def initialize(self) -> None:
        async with self._initialization_lock:
            if self._initialized:
                return
            try:
                exists = await asyncio.to_thread(
                    self._client.bucket_exists,
                    self.bucket,
                )
                if not exists:
                    if not self._auto_create_bucket:
                        raise ObjectStorageUnavailableError(
                            f"MinIO bucket {self.bucket!r} does not exist"
                        )
                    await asyncio.to_thread(
                        self._client.make_bucket,
                        self.bucket,
                        location=self._region,
                    )
            except ObjectStorageUnavailableError:
                raise
            except Exception as exc:
                raise ObjectStorageUnavailableError(
                    "MinIO bucket initialization failed"
                ) from exc
            self._initialized = True

    async def ping(self) -> None:
        try:
            exists = await asyncio.to_thread(
                self._client.bucket_exists,
                self.bucket,
            )
        except Exception as exc:
            raise ObjectStorageUnavailableError("MinIO is unavailable") from exc
        if not exists:
            raise ObjectStorageUnavailableError(
                f"MinIO bucket {self.bucket!r} does not exist"
            )

    async def put_object(
        self,
        *,
        object_key: str,
        data: BinaryIO,
        length: int,
        content_type: str,
        metadata: dict[str, str] | None = None,
    ) -> StoredObject:
        await self.initialize()
        try:
            result = await asyncio.to_thread(
                self._client.put_object,
                self.bucket,
                object_key,
                data,
                length,
                content_type=content_type,
                metadata=metadata,
            )
        except Exception as exc:
            raise ObjectStorageUnavailableError("MinIO object upload failed") from exc
        return StoredObject(
            bucket=self.bucket,
            object_key=object_key,
            etag=getattr(result, "etag", None),
            version_id=getattr(result, "version_id", None),
        )

    async def remove_object(self, *, object_key: str) -> None:
        await self.initialize()
        try:
            await asyncio.to_thread(
                self._client.remove_object,
                self.bucket,
                object_key,
            )
        except S3Error as exc:
            if exc.code in {"NoSuchKey", "NoSuchObject"}:
                return
            raise ObjectStorageUnavailableError("MinIO object deletion failed") from exc
        except Exception as exc:
            raise ObjectStorageUnavailableError("MinIO object deletion failed") from exc

    async def stat_object(self, *, object_key: str) -> ObjectStat:
        await self.initialize()
        try:
            result = await asyncio.to_thread(
                self._client.stat_object,
                self.bucket,
                object_key,
            )
        except Exception as exc:
            raise ObjectStorageUnavailableError("MinIO object stat failed") from exc
        return ObjectStat(
            bucket=self.bucket,
            object_key=object_key,
            size=result.size,
            content_type=getattr(result, "content_type", None),
            etag=getattr(result, "etag", None),
        )

    async def download_object(
        self,
        *,
        object_key: str,
        destination: BinaryIO,
    ) -> DownloadedObject:
        await self.initialize()

        def download() -> int:
            response = self._client.get_object(self.bucket, object_key)
            size = 0
            try:
                while chunk := response.read(1024 * 1024):
                    destination.write(chunk)
                    size += len(chunk)
            finally:
                response.close()
                response.release_conn()
            destination.seek(0)
            return size

        try:
            size = await asyncio.to_thread(download)
        except Exception as exc:
            raise ObjectStorageUnavailableError(
                "MinIO object download failed"
            ) from exc
        return DownloadedObject(
            bucket=self.bucket,
            object_key=object_key,
            size=size,
        )
