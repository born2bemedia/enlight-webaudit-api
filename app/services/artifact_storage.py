import asyncio
import mimetypes
import shutil
from functools import lru_cache
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import Settings, get_settings


ARTIFACT_FILENAMES = {"desktop.png", "mobile.png", "report.html", "report.pdf"}
DEFAULT_CONTENT_TYPES = {
    "desktop.png": "image/png",
    "mobile.png": "image/png",
    "report.html": "text/html; charset=utf-8",
    "report.pdf": "application/pdf",
}


def artifact_key(job_id: str, filename: str) -> str:
    if filename not in ARTIFACT_FILENAMES:
        raise ValueError(f"Unsupported artifact filename: {filename}")
    return f"reports/{job_id}/{filename}"


def artifact_url(job_id: str, filename: str) -> str:
    settings = get_settings()
    return f"{settings.resolved_base_url}{settings.api_v1_prefix}/site-report/{job_id}/artifacts/{filename}"


def guess_content_type(filename: str) -> str:
    return DEFAULT_CONTENT_TYPES.get(filename) or mimetypes.guess_type(filename)[0] or "application/octet-stream"


class ArtifactNotFoundError(FileNotFoundError):
    """Raised when a report artifact cannot be found in the configured storage backend."""


class ArtifactStorage:
    async def upload_file(self, local_path: str, key: str, content_type: str) -> None:
        raise NotImplementedError

    async def read_bytes(self, key: str) -> bytes:
        raise NotImplementedError


class LocalArtifactStorage(ArtifactStorage):
    def __init__(self, settings: Settings):
        self.root = Path(settings.storage_dir).resolve()

    def key_to_path(self, key: str) -> Path:
        return (self.root / Path(key)).resolve()

    async def upload_file(self, local_path: str, key: str, content_type: str) -> None:
        _ = content_type
        source = Path(local_path).resolve()
        target = self.key_to_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        if source == target:
            return
        await asyncio.to_thread(shutil.copyfile, source, target)

    async def read_bytes(self, key: str) -> bytes:
        path = self.key_to_path(key)
        if not path.exists():
            raise ArtifactNotFoundError(key)
        return await asyncio.to_thread(path.read_bytes)


class S3ArtifactStorage(ArtifactStorage):
    def __init__(self, settings: Settings):
        missing = [
            name
            for name, value in {
                "ARTIFACT_BUCKET_NAME": settings.artifact_bucket_name,
                "ARTIFACT_BUCKET_ENDPOINT": settings.artifact_bucket_endpoint,
                "ARTIFACT_ACCESS_KEY_ID": settings.artifact_access_key_id,
                "ARTIFACT_SECRET_ACCESS_KEY": settings.artifact_secret_access_key,
            }.items()
            if not value
        ]
        if missing:
            raise RuntimeError(f"S3 artifact storage is enabled but missing variables: {', '.join(missing)}")

        self.bucket_name = settings.artifact_bucket_name or ""
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.artifact_bucket_endpoint,
            aws_access_key_id=settings.artifact_access_key_id,
            aws_secret_access_key=settings.artifact_secret_access_key,
            region_name=settings.artifact_bucket_region or None,
            config=Config(s3={"addressing_style": settings.artifact_bucket_addressing_style}),
        )

    async def upload_file(self, local_path: str, key: str, content_type: str) -> None:
        def _upload() -> None:
            self.client.upload_file(
                local_path,
                self.bucket_name,
                key,
                ExtraArgs={"ContentType": content_type},
            )

        await asyncio.to_thread(_upload)

    async def read_bytes(self, key: str) -> bytes:
        def _download() -> bytes:
            try:
                response = self.client.get_object(Bucket=self.bucket_name, Key=key)
            except ClientError as exc:
                error_code = exc.response.get("Error", {}).get("Code")
                if error_code in {"NoSuchKey", "404"}:
                    raise ArtifactNotFoundError(key) from exc
                raise
            return response["Body"].read()

        return await asyncio.to_thread(_download)


@lru_cache
def get_artifact_storage() -> ArtifactStorage:
    settings = get_settings()
    if settings.artifact_storage_is_s3:
        return S3ArtifactStorage(settings)
    return LocalArtifactStorage(settings)


async def persist_site_report_artifacts(job_id: str, artifact_paths: dict[str, str]) -> dict[str, str]:
    storage = get_artifact_storage()
    keys: dict[str, str] = {}
    for filename, local_path in artifact_paths.items():
        key = artifact_key(job_id, filename)
        await storage.upload_file(local_path, key, guess_content_type(filename))
        keys[filename] = key
    return keys
