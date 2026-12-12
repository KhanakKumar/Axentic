"""Offline tests (no network / no API key needed):  python -m unittest discover -s tests -v"""
import hashlib
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import auth          # noqa: E402
import config        # noqa: E402
import ingest        # noqa: E402
import orchestrator  # noqa: E402
import permissions   # noqa: E402
import sync_changes  # noqa: E402

U = auth.User


class ChunkingTests(unittest.TestCase):
    def test_bounded_and_complete(self):
        text = "\n\n".join(f"Paragraph {i}. " + "word " * 60 for i in range(40))
        chunks = ingest.chunk_text(text, size=500, overlap=80)
        self.assertGreater(len(chunks), 5)
        self.assertTrue(all(len(c) <= 500 + 80 + 4 for c in chunks))
        self.assertIn("Paragraph 39", chunks[-1])

    def test_oversized_paragraph_is_split(self):
        chunks = ingest.chunk_text("x" * 5000, size=1000, overlap=100)
        self.assertGreaterEqual(len(chunks), 5)

    def test_empty(self):
        self.assertEqual(ingest.chunk_text("   \n\n  "), [])


class FrontMatterTests(unittest.TestCase):
    def test_parse(self):
        meta, body = ingest.parse_front_matter(
            "---\nallowed_roles: [manager, developer]\nteam: backend\n---\n# Hi\ntext")
        self.assertEqual(meta["allowed_roles"], ["manager", "developer"])
        self.assertEqual(meta["team"], "backend")
        self.assertTrue(body.startswith("# Hi"))

    def test_none(self):
        self.assertEqual(ingest.parse_front_matter("# Hi")[0], {})


class PolicyTests(unittest.TestCase):
    def test_folder_baseline(self):
        p = permissions.resolve_policy("developer")
        self.assertEqual(p["roles"], ["developer", "manager"])

    def test_front_matter_can_only_narrow(self):
        p = permissions.resolve_policy("developer", {"allowed_roles": ["developer", "manager"]})
        self.assertEqual(p["roles"], ["developer", "manager"])

    def test_unknown_folder_fails_closed(self):
        self.assertIsNone(permissions.resolve_policy("mystery"))

    def test_restricted_has_no_readers(self):
        self.assertEqual(permissions.resolve_policy("restricted")["roles"], [])

    def test_unknown_role_rejected(self):
        with self.assertRaises(ValueError):
            permissions.resolve_policy("common", {"allowed_roles": ["root"]})

    def test_team_narrowing_only_from_shared(self):
        self.assertEqual(permissions.resolve_policy("common", {"team": "backend"})["team"], "backend")
        self.assertEqual(permissions.resolve_policy("developer", {"team": "all"})["team"], "all")


class FilterTests(unittest.TestCase):
    def test_pm_where(self):
        self.assertEqual(
            permissions.build_where(U("a", "manager", "*", "manager@example.com")),
            {permissions.principal_flag("email", "manager@example.com"): True},
        )

    def test_dev_where_has_role_scope(self):
        w = permissions.build_where(U("b", "developer", "backend", "dev@example.com"))
        self.assertEqual(w, {permissions.principal_flag("email", "dev@example.com"): True})

    def test_unknown_role_raises(self):
        with self.assertRaises(PermissionError):
            permissions.build_where(U("x", "admin", "*"))

    def test_is_allowed(self):
        meta = permissions.chunk_metadata(permissions.resolve_policy("developer", {"team": "backend"}))
        meta[permissions.principal_flag("email", "b@example.com")] = True
        self.assertTrue(permissions.is_allowed(U("b", "developer", "backend", "b@example.com"), meta))
        self.assertFalse(permissions.is_allowed(U("d", "developer", "frontend", "d@example.com"), meta))
        self.assertFalse(permissions.is_allowed(U("c", "qa_tester", "qa"), meta))
        self.assertFalse(permissions.is_allowed(U("a", "manager", "*", "a@example.com"), meta))

    def test_metadata_policy_preserves_individual_drive_users(self):
        policy = permissions.resolve_metadata_policy(
            [{"read": {"users": ["drive-id"], "user_emails": ["Manager@Example.com"], "groups": []}}]
        )
        self.assertEqual(policy["allowed_ids"], ["drive-id"])
        self.assertEqual(policy["allowed_emails"], ["manager@example.com"])

    def test_manager_only_document_is_not_allowed_to_developer(self):
        policy = permissions.resolve_metadata_policy(
            [{"read": {"users": ["manager-id"], "user_emails": ["manager@example.com"], "groups": []}}]
        )
        metadata = permissions.chunk_metadata(policy)
        self.assertTrue(permissions.is_allowed(U("manager", "manager", "*", "manager@example.com"), metadata))
        self.assertFalse(permissions.is_allowed(U("developer", "developer", "all", "developer@example.com"), metadata))

    def test_explicit_developer_access_to_manager_folder_is_allowed(self):
        policy = permissions.resolve_metadata_policy(
            [{"read": {"users": ["developer-id"], "user_emails": ["developer@example.com"], "groups": []}}]
        )
        metadata = permissions.chunk_metadata(policy)
        self.assertTrue(
            permissions.is_allowed(
                U("developer", "developer", "all", "developer@example.com"), metadata
            )
        )

    def test_filedata_sidecar_permissions_are_loaded(self):
        with tempfile.TemporaryDirectory() as directory:
            document = Path(directory) / "report.md"
            document.write_text("# Report\ncontent", encoding="utf-8")
            document.with_name("report.md.json").write_text(
                '{"metadata": {"permissions_data": [{"read": '
                '{"users": [], "groups": ["manager-group"]}}]}}',
                encoding="utf-8",
            )
            self.assertEqual(
                ingest.load_permission_metadata(document),
                [{"read": {"users": [], "groups": ["manager-group"]}}],
            )

    def test_unstructured_json_output_contains_text_and_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "drive-document.pdf.json"
            output.write_text(
                json.dumps(
                    [{
                        "text": "Manager content",
                        "metadata": {
                            "permissions_data": [{
                                "read": {
                                    "users": ["manager-id"],
                                    "user_emails": ["manager@example.com"],
                                    "groups": [],
                                }
                            }]
                        },
                    }]
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                ingest.load_document(output),
                ("Manager content", {}),
            )
            self.assertEqual(
                ingest.load_permission_metadata(output),
                [{"read": {"users": ["manager-id"], "user_emails": [
                    "manager@example.com"
                ], "groups": []}}],
            )

    def test_single_chunk_json_contains_text_and_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "chunk-0001.json"
            output.write_text(
                json.dumps({
                    "type": "CompositeElement",
                    "text": "Manager chunk",
                    "metadata": {
                        "permissions_data": [{
                            "read": {
                                "users": ["manager-id"],
                                "user_emails": ["manager@example.com"],
                                "groups": [],
                            }
                        }]
                    },
                }),
                encoding="utf-8",
            )
            self.assertEqual(ingest.load_document(output), ("Manager chunk", {}))
            self.assertEqual(
                ingest.load_permission_metadata(output),
                [{
                    "read": {
                        "users": ["manager-id"],
                        "user_emails": ["manager@example.com"],
                        "groups": [],
                    }
                }],
            )


class DriveChangeSyncTests(unittest.TestCase):
    def test_deleted_and_permission_changed_chunks_are_processed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data_path = root / "data"
            data_path.mkdir()

            deleted = data_path / "deleted.chunk-0001.json"
            deleted.write_text(json.dumps({
                "file_id": "deleted-file",
                "metadata": {"data_source": {"record_locator": {"file_id": "deleted-file"}}},
            }))
            changed = data_path / "changed.chunk-0001.json"
            changed.write_text(json.dumps({
                "file_id": "changed-file",
                "metadata": {
                    "data_source": {
                        "record_locator": {"file_id": "changed-file"},
                        "permissions_data": [],
                    }
                },
            }))

            report_path = root / "page_token_changes.txt"
            report_path.write_text(
                "Changed Permissions:\n"
                "- changed-file\n\n"
                "Deleted:\n"
                "- deleted-file\n",
                encoding="utf-8",
            )
            state_path = root / "page_token.json"
            state_path.write_text(json.dumps({
                "files": {
                    "changed-file": {
                        "permissions": [
                            {
                                "id": "permission-1",
                                "type": "user",
                                "emailAddress": "User@example.com",
                                "role": "writer",
                            }
                        ]
                    }
                }
            }))

            stats = sync_changes.process_change_report(
                report_path, state_path, data_path
            )

            self.assertEqual(stats, {
                "deleted": 1,
                "permissions_updated": 1,
            })
            self.assertFalse(deleted.exists())
            updated = json.loads(changed.read_text(encoding="utf-8"))
            permissions_data = updated["metadata"]["data_source"]["permissions_data"]
            self.assertEqual(
                permissions_data,
                [
                    {
                        "read": {
                            "users": ["permission-1"],
                            "user_emails": ["user@example.com"],
                            "groups": [],
                        }
                    },
                    {
                        "update": {
                            "users": ["permission-1"],
                            "user_emails": ["user@example.com"],
                            "groups": [],
                        }
                    },
                    {
                        "delete": {
                            "users": [],
                            "user_emails": [],
                            "groups": [],
                        }
                    },
                ],
            )


class ReindexCheckTests(unittest.TestCase):
    def setUp(self):
        self._data_path = config.DATA_PATH
        self._manifest_path = config.MANIFEST_PATH
        self._require_permission_metadata = config.REQUIRE_PERMISSION_METADATA
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        config.DATA_PATH = root / "data"
        config.DATA_PATH.mkdir()
        config.MANIFEST_PATH = root / "manifest.json"
        config.REQUIRE_PERMISSION_METADATA = False

    def tearDown(self):
        config.DATA_PATH = self._data_path
        config.MANIFEST_PATH = self._manifest_path
        config.REQUIRE_PERMISSION_METADATA = self._require_permission_metadata
        self._tmp.cleanup()

    def test_manifest_detects_new_changed_and_unchanged_documents(self):
        document = config.DATA_PATH / "developer" / "report.md"
        document.parent.mkdir()
        document.write_text("# Report\nOriginal content", encoding="utf-8")
        self.assertTrue(ingest.needs_reindex())

        policy = permissions.resolve_policy("developer", {})
        digest = hashlib.sha256(
            document.read_bytes() + json.dumps(policy, sort_keys=True).encode()
        ).hexdigest()
        config.MANIFEST_PATH.write_text(
            json.dumps({"developer/report.md": digest}), encoding="utf-8"
        )
        self.assertFalse(ingest.needs_reindex())

        document.write_text("# Report\nUpdated content", encoding="utf-8")
        self.assertTrue(ingest.needs_reindex())

    def test_unindexable_empty_document_does_not_trigger_reindex(self):
        document = config.DATA_PATH / "developer" / "empty.md"
        document.parent.mkdir()
        document.write_text("   \n", encoding="utf-8")
        config.MANIFEST_PATH.write_text("{}", encoding="utf-8")

        self.assertFalse(ingest.needs_reindex())


class OrchestrationTests(unittest.TestCase):
    def test_ingestion_runs_google_drive_pipeline_with_rag_output(self):
        with (
            patch.dict("os.environ", {"UNSTRUCTURED_INGEST_PYTHON": "test-python"}),
            patch("orchestrator.subprocess.run") as process,
        ):
            orchestrator.run_ingestion()

        args, kwargs = process.call_args
        ingest_dir = config.BASE_DIR.parent / "unstructured-ingest"
        self.assertEqual(args[0][0], "test-python")
        self.assertEqual(
            args[0][1],
            str(ingest_dir / "examples" / "google_drive.py"),
        )
        self.assertEqual(kwargs["cwd"], ingest_dir)
        self.assertEqual(kwargs["env"]["RAG_DATA_PATH"], str(config.DATA_PATH))
        self.assertTrue(kwargs["check"])

    def test_refresh_skips_indexing_when_manifest_is_current(self):
        events = []
        with (
            patch("orchestrator.run_ingestion", side_effect=lambda: events.append("ingest")),
            patch(
                "sync_changes.run",
                side_effect=lambda: events.append("sync") or {
                    "deleted": 0,
                    "permissions_updated": 0,
                },
            ),
            patch(
                "ingest.needs_reindex",
                side_effect=lambda: events.append("check") or False,
            ),
            patch("ingest.run") as reindex,
        ):
            result = orchestrator.run()

        self.assertEqual(events, ["ingest", "sync", "check"])
        self.assertIsNone(result["index_stats"])
        reindex.assert_not_called()

    def test_refresh_reindexes_after_ingestion_and_sync(self):
        events = []
        stats = {"indexed": 1, "chunks": 2, "unchanged": 0, "skipped": 0, "removed": 0}
        with (
            patch("orchestrator.run_ingestion", side_effect=lambda: events.append("ingest")),
            patch(
                "sync_changes.run",
                side_effect=lambda: events.append("sync") or {
                    "deleted": 0,
                    "permissions_updated": 0,
                },
            ),
            patch("ingest.needs_reindex", return_value=True),
            patch("ingest.run", side_effect=lambda: events.append("index") or stats),
            patch("audit.log"),
        ):
            result = orchestrator.run()

        self.assertEqual(events, ["ingest", "sync", "index"])
        self.assertEqual(result["index_stats"], stats)


class AuthTests(unittest.TestCase):
    def setUp(self):
        self._orig = config.AUTH_PATH
        self._tmp = tempfile.TemporaryDirectory()
        config.AUTH_PATH = Path(self._tmp.name) / "users.json"

    def tearDown(self):
        config.AUTH_PATH = self._orig
        self._tmp.cleanup()

    def test_roundtrip(self):
        auth.add_user(
            "bob", "correct-horse", "developer", "backend",
            drive_email="bob@example.com",
            drive_permission_id="drive-bob",
        )
        user = auth.authenticate("bob", "correct-horse")
        self.assertEqual((user.role, user.team), ("developer", "backend"))
        self.assertEqual(user.drive_email, "bob@example.com")
        self.assertEqual(user.drive_permission_id, "drive-bob")
        self.assertIsNone(auth.authenticate("bob", "wrong-password"))
        self.assertIsNone(auth.authenticate("nobody", "whatever1"))

    def test_validation(self):
        with self.assertRaises(ValueError):
            auth.add_user("bob", "short", "developer", "backend")
        with self.assertRaises(ValueError):
            auth.add_user("bob", "long-enough", "developer", "not valid")
        with self.assertRaises(ValueError):
            auth.add_user("bob", "long-enough", "superuser", "x")

    def test_manager_team_is_wildcard_and_file_is_private(self):
        auth.add_user("alice", "long-enough", "manager", "backend")
        self.assertEqual(auth.authenticate("alice", "long-enough").team, "*")
        self.assertEqual(oct(config.AUTH_PATH.stat().st_mode & 0o777), "0o600")


if __name__ == "__main__":
    unittest.main()
