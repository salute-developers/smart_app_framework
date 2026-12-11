import fnmatch
from datetime import timezone
from email.utils import format_datetime

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

import core.logging.logger_constants as log_const
from core.db_adapter.ceph.ceph_io import CephIO
from core.db_adapter.db_adapter import DBAdapter
from core.logging.logger_utils import log
from core.monitoring.monitoring import monitoring


class CephAdapter(DBAdapter):
    def __init__(self, config):
        self._bucket = None
        super().__init__(config)

    def connect(self):
        try:
            scheme = "https" if self.config["is_secure"] else "http"
            port = self.config["port"]
            endpoint_url = f'{scheme}://{self.config["host"]}'
            if port is not None:
                endpoint_url += f":{port}"
            self._client = boto3.client(
                "s3",
                aws_access_key_id=self.config["access_key"],
                aws_secret_access_key=self.config["secret_key"],
                endpoint_url=endpoint_url,
                region_name=self.config.get("region_name", "us-east-1"),
                verify=self.config.get("verify", False),
                config=Config(
                    signature_version=self.config.get("signature_version", "s3"),
                    s3={"addressing_style": "path"},
                    response_checksum_validation="when_required",
                ),
            )
            self._bucket = self.config["bucket"]
            self._client.head_bucket(Bucket=self._bucket)
        except Exception:
            log("CephAdapter connect error",
                params={log_const.KEY_NAME: log_const.HANDLED_EXCEPTION_VALUE},
                level="ERROR",
                exc_info=True)
            monitoring.got_counter("ceph_connection_exception")
            raise

    @property
    def _handled_exception(self):
        return ClientError, BotoCoreError

    @property
    def source(self):
        return self

    def _list_dir(self, path):
        pages = self._client.get_paginator("list_objects").paginate(Bucket=self._bucket, Prefix=str(path))
        return [item["Key"] for page in pages for item in page.get("Contents", [])]

    def _open(self, filename, mode, *args, **kwargs):
        io_config = {"filename": filename,
                     "mode": mode,
                     "bucket": self._bucket,
                     "client": self._client,
                     "try_count": self.config.get("read_tries")}
        return CephIO(io_config)

    def _on_prepare(self):
        self.connect()

    def _get_counter_name(self):
        return "ceph_adapter"

    def _glob(self, path, pattern):
        files_list = self._list_dir(path)
        filtered = fnmatch.filter(files_list, pattern)
        return filtered

    def _path_exists(self, path):
        response = self._client.list_objects(Bucket=self._bucket, Prefix=str(path), MaxKeys=1)
        return bool(response.get("Contents"))

    def _mtime(self, path):
        try:
            response = self._client.head_object(Bucket=self._bucket, Key=str(path))
        except ClientError as error:
            if error.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise
        modified = response.get("LastModified")
        if modified is not None:
            return format_datetime(modified.astimezone(timezone.utc), usegmt=True)
