import io
import ssl
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError, EndpointConnectionError, IncompleteReadError
from botocore.response import StreamingBody
from botocore.stub import Stubber

from core.db_adapter.ceph.ceph_adapter import CephAdapter
from core.db_adapter.ceph.ceph_exception import CephIOFileNotFoundException, CephIOMaxRetryReached


class CephAdapterTest(unittest.TestCase):
    def setUp(self):
        self.config = {
            "access_key": "test-access-key",
            "secret_key": "test-secret-key",
            "host": "ceph.example.test",
            "port": 7480,
            "is_secure": False,
            "bucket": "resources",
            "read_tries": 2,
        }
        self.client = boto3.client(
            "s3", endpoint_url="http://ceph.example.test:7480", region_name="us-east-1",
            aws_access_key_id="test-access-key", aws_secret_access_key="test-secret-key",
            config=Config(signature_version="s3", s3={"addressing_style": "path"}),
        )
        self.addCleanup(self.client.close)
        self.stubber = Stubber(self.client)
        self.stubber.activate()
        self.addCleanup(self.stubber.deactivate)
        self.addCleanup(self.stubber.assert_no_pending_responses)
        self.adapter = CephAdapter(self.config)
        self.adapter._client = self.client
        self.adapter._bucket = self.config["bucket"]

    def test_connect_with_existing_config(self):
        self.stubber.add_response("head_bucket", {}, {"Bucket": "resources"})
        ssl_context_factory = ssl._create_default_https_context
        with patch("core.db_adapter.ceph.ceph_adapter.boto3.client", return_value=self.client) as factory:
            self.adapter.connect()
        kwargs = factory.call_args.kwargs
        factory.assert_called_once()
        self.assertEqual(factory.call_args.args, ("s3",))
        self.assertEqual(kwargs["endpoint_url"], "http://ceph.example.test:7480")
        self.assertEqual(kwargs["aws_access_key_id"], self.config["access_key"])
        self.assertEqual(kwargs["aws_secret_access_key"], self.config["secret_key"])
        self.assertEqual(kwargs["region_name"], "us-east-1")
        self.assertFalse(kwargs["verify"])
        self.assertEqual(kwargs["config"].s3["addressing_style"], "path")
        self.assertEqual(kwargs["config"].signature_version, "s3")
        self.assertEqual(kwargs["config"].response_checksum_validation, "when_required")
        self.assertIs(ssl._create_default_https_context, ssl_context_factory)
        self.assertIs(self.adapter.source, self.adapter)

    def test_connect_https_without_explicit_port(self):
        self.config.update(is_secure=True, port=None)
        self.stubber.add_response("head_bucket", {}, {"Bucket": "resources"})
        with patch("core.db_adapter.ceph.ceph_adapter.boto3.client", return_value=self.client) as factory:
            self.adapter.connect()
        self.assertEqual(factory.call_args.kwargs["endpoint_url"], "https://ceph.example.test")

    def test_connect_accepts_optional_sdk_settings(self):
        self.config.update(is_secure=True, port=443, verify="/test/ca.pem",
                           signature_version="s3v4", region_name="test-region")
        self.stubber.add_response("head_bucket", {}, {"Bucket": "resources"})
        with patch("core.db_adapter.ceph.ceph_adapter.boto3.client", return_value=self.client) as factory:
            self.adapter.connect()
        kwargs = factory.call_args.kwargs
        self.assertEqual(kwargs["endpoint_url"], "https://ceph.example.test:443")
        self.assertEqual(kwargs["verify"], "/test/ca.pem")
        self.assertEqual(kwargs["region_name"], "test-region")
        self.assertEqual(kwargs["config"].signature_version, "s3v4")

    def test_connect_rejects_inaccessible_bucket(self):
        self.stubber.add_client_error("head_bucket", "AccessDenied", http_status_code=403,
                                      expected_params={"Bucket": "resources"})
        with patch("core.db_adapter.ceph.ceph_adapter.boto3.client", return_value=self.client):
            with self.assertRaises(ClientError):
                self.adapter.connect()

    def test_list_dir_reads_all_pages(self):
        self.stubber.add_response(
            "list_objects",
            {"Contents": [{"Key": "configs/a.yml"}], "IsTruncated": True, "NextMarker": "configs/a.yml"},
            {"Bucket": "resources", "Prefix": "configs/"},
        )
        self.stubber.add_response(
            "list_objects", {"Contents": [{"Key": "configs/b.yml"}], "IsTruncated": False},
            {"Bucket": "resources", "Prefix": "configs/", "Marker": "configs/a.yml"},
        )
        self.assertEqual(self.adapter.list_dir("configs/"), ["configs/a.yml", "configs/b.yml"])

    def test_list_dir_handles_empty_prefix(self):
        self.stubber.add_response("list_objects", {}, {"Bucket": "resources", "Prefix": "missing/"})
        self.assertEqual(self.adapter.list_dir("missing/"), [])

    def test_glob_filters_object_names(self):
        self.stubber.add_response(
            "list_objects", {"Contents": [{"Key": "configs/a.yml"}, {"Key": "configs/b.json"}]},
            {"Bucket": "resources", "Prefix": "configs/"},
        )
        self.assertEqual(self.adapter.glob("configs/", "*.yml"), ["configs/a.yml"])

    def test_path_exists_supports_prefixes_and_missing_paths(self):
        self.stubber.add_response(
            "list_objects", {"Contents": [{"Key": "configs/a.yml"}]},
            {"Bucket": "resources", "Prefix": "configs/", "MaxKeys": 1},
        )
        self.stubber.add_response(
            "list_objects", {}, {"Bucket": "resources", "Prefix": "missing/", "MaxKeys": 1},
        )
        self.assertTrue(self.adapter.path_exists("configs/"))
        self.assertFalse(self.adapter.path_exists("missing/"))

    def test_mtime_preserves_http_date_string(self):
        self.stubber.add_response(
            "head_object", {"LastModified": datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)},
            {"Bucket": "resources", "Key": "configs/a.yml"},
        )
        self.assertEqual(self.adapter.mtime(Path("configs/a.yml")), "Mon, 07 Dec 2026 12:00:00 GMT")

    def test_mtime_returns_none_for_missing_object(self):
        for code in ("404", "NoSuchKey", "NotFound"):
            with self.subTest(code=code):
                self.stubber.add_client_error(
                    "head_object", code, http_status_code=404,
                    expected_params={"Bucket": "resources", "Key": "missing"},
                )
                self.assertIsNone(self.adapter.mtime("missing"))

    def test_mtime_does_not_hide_access_denied(self):
        self.stubber.add_client_error(
            "head_object", "AccessDenied", http_status_code=403,
            expected_params={"Bucket": "resources", "Key": "protected"},
        )
        with self.assertRaises(ClientError):
            self.adapter._mtime("protected")

    def test_open_text_binary_and_empty_files(self):
        for mode, data, expected in (("r", "Привет".encode(), "Привет"), ("rb", b"\x00\xff", b"\x00\xff"),
                                     ("r", b"", ""), ("rb", b"", b"")):
            with self.subTest(mode=mode, data=data):
                raw = io.BytesIO(data)
                self.stubber.add_response(
                    "get_object", {"Body": StreamingBody(raw, len(data))},
                    {"Bucket": "resources", "Key": "file"},
                )
                with self.adapter.open(Path("file"), mode) as stream:
                    self.assertEqual(stream.read(), expected)
                self.assertTrue(raw.closed)

    def test_open_missing_object_raises_file_not_found(self):
        for code in ("NoSuchKey", "404", "NotFound"):
            with self.subTest(code=code):
                self.stubber.add_client_error(
                    "get_object", code, http_status_code=404,
                    expected_params={"Bucket": "resources", "Key": "missing"},
                )
                with self.assertRaises(CephIOFileNotFoundException):
                    with self.adapter.open("missing", "rb"):
                        self.fail("Missing object was opened")

    def test_open_does_not_hide_access_denied(self):
        self.stubber.add_client_error(
            "get_object", "AccessDenied", http_status_code=403,
            expected_params={"Bucket": "resources", "Key": "protected"},
        )
        with self.assertRaises(ClientError):
            with self.adapter.open("protected", "rb"):
                self.fail("Protected object was opened")

    def test_open_retries_connection_error(self):
        with patch.object(self.client, "get_object", side_effect=[
            EndpointConnectionError(endpoint_url="http://ceph.example.test:7480"),
            {"Body": StreamingBody(io.BytesIO(b"ok"), 2)},
        ]) as get_object:
            with self.adapter.open("file", "rb") as stream:
                self.assertEqual(stream.read(), b"ok")
        self.assertEqual(get_object.call_count, 2)

    def test_partial_read_is_closed_and_retried_from_start(self):
        broken_body = Mock()
        broken_body.read.side_effect = IncompleteReadError(actual_bytes=1, expected_bytes=2)
        with patch.object(self.client, "get_object", side_effect=[
            {"Body": broken_body}, {"Body": StreamingBody(io.BytesIO(b"ok"), 2)},
        ]) as get_object:
            with self.adapter.open("file", "rb") as stream:
                self.assertEqual(stream.read(), b"ok")
        broken_body.close.assert_called_once_with()
        self.assertEqual(get_object.call_count, 2)

    def test_open_respects_read_tries(self):
        with patch.object(self.client, "get_object", side_effect=EndpointConnectionError(endpoint_url="http://ceph")) \
                as get_object:
            with self.assertRaises(CephIOMaxRetryReached):
                with self.adapter.open("file", "rb"):
                    self.fail("Unreachable object was opened")
        self.assertEqual(get_object.call_count, self.config["read_tries"])

    def test_open_rejects_unsupported_mode_without_network_call(self):
        with self.assertRaises(ValueError):
            with self.adapter.open("file", "wb"):
                self.fail("Write mode was accepted")
