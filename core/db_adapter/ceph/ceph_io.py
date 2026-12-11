import io
from contextlib import closing

from botocore.exceptions import ClientError, HTTPClientError, IncompleteReadError
from botocore.exceptions import ConnectionError as BotoConnectionError

from core.db_adapter.ceph.ceph_exception import CephIOMaxRetryReached, CephIOFileNotFoundException
from core.utils.rerunable import Rerunable


class CephIO(Rerunable):
    def __init__(self, config):
        super().__init__(config)
        self.bucket = config["bucket"]
        self.client = config["client"]
        self.filename = config["filename"]
        self.mode = config["mode"]

    @property
    def _handled_exception(self):
        return ConnectionError, BotoConnectionError, HTTPClientError, IncompleteReadError

    def _on_prepare(self):
        pass

    def _on_all_tries_fail(self):
        raise CephIOMaxRetryReached(f"Can't get key from {self.bucket} in case of {str(self._handled_exception)}.")

    def _read_object(self):
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=str(self.filename))
        except ClientError as error:
            if error.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
                raise CephIOFileNotFoundException(f"{self.filename} is not exist.") from error
            raise
        with closing(response["Body"]) as body:
            return body.read()

    def __enter__(self):
        if self.mode not in {"r", "rb"}:
            raise ValueError(f"Unsupported Ceph file mode: {self.mode}")
        data = self._run(self._read_object)
        if self.mode == "r":
            return io.StringIO(data.decode("utf-8"))
        return io.BytesIO(data)

    def __exit__(self, type, value, traceback):
        pass
