import argparse
import io
import json
import tempfile
import threading
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import build_opener, ProxyHandler

import docs_auth
import google_docs as docs


class Reply(io.BytesIO):
    def __init__(self, value, mime="application/json"):
        super().__init__(value.encode() if isinstance(value, str) else json.dumps(value).encode())
        self.headers = Message()
        self.headers["Content-Type"] = mime


class ProjectClientTests(unittest.TestCase):
    def test_oauth_round_trip(self):
        requests = []
        def fake_browser(url):
            query = parse_qs(urlsplit(url).query)
            self.assertEqual(query["scope"], [docs_auth.SCOPE])
            self.assertEqual(query["code_challenge_method"], ["S256"])
            callback = query["redirect_uri"][0] + "?" + urlencode({"code": "test", "state": query["state"][0]})
            def visit():
                with build_opener(ProxyHandler({})).open(callback, timeout=5) as reply:
                    reply.read()
            threading.Thread(target=visit, daemon=True).start()
            return True

        def exchange(fields):
            requests.append(fields)
            return {"refresh_token": "fixture-refresh", "access_token": "fixture-access"}

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            client = path / "desktop.json"
            client.write_text(json.dumps({"installed": {"client_id": "test", "client_secret": "fixture-secret"}}))
            with patch.object(docs_auth, "STORE", path), patch.object(docs_auth, "SESSION", path / "session"), \
                 patch.object(docs_auth.webbrowser, "open", fake_browser), patch.object(docs_auth, "exchange", exchange):
                docs_auth.login(client)
                self.assertEqual(docs_auth.access_token(), "fixture-access")
            self.assertEqual([r["grant_type"] for r in requests], ["authorization_code", "refresh_token"])

    def test_mcp_session_and_read(self):
        calls = []
        def exchange(req, timeout):
            m = json.loads(req.data)
            calls.append(m["method"])
            self.assertEqual(m["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"], docs.VERSION)
            if m["method"] == "tools/list":
                return Reply({"result": {"tools": [{"name": "docs.read_doc"}]}})
            if m["method"] == "tools/call":
                self.assertTrue(m["params"]["arguments"]["commentsIncluded"])
                event = {"id": m["id"], "result": {"structuredContent": {"documentId": "test"}}}
                return Reply("data: " + json.dumps(event) + "\n\n", "text/event-stream")
            return Reply("")
        with patch.object(docs.opener, "open", exchange):
            client = docs.Docs("dummy")
            result = client.tool("read_doc", {"documentId": "test", "commentsIncluded": True})
        self.assertEqual(result["structuredContent"]["documentId"], "test")
        self.assertEqual(calls, ["tools/list", "tools/call"])

    def test_google_consent_replay(self):
        client = docs.Docs("dummy")
        responses = [{"tools": [{"name": "update_doc"}]},
                     {"resultType": "input_required", "requestState": "opaque",
                      "inputRequests": {"approval_choice": {"method": "elicitation/create"}}},
                     {"resultType": "complete"}]
        args = {"documentId": "fixture"}
        with patch.object(client, "call", side_effect=responses) as send, \
             patch.object(docs, "ask_google_approval", return_value={"action": "cancel"}):
            self.assertEqual(client.tool("update_doc", args)["resultType"], "complete")
            replay = send.call_args.args[1]
            self.assertEqual(replay["arguments"], args)
            self.assertEqual(replay["requestState"], "opaque")
            self.assertEqual(replay["inputResponses"]["approval_choice"], {"action": "cancel"})

    def test_read_restores_threads_omitted_by_mcp(self):
        doc = {"commentsViewMode": "COMMENTS_VIEW_MODE_INCLUDED", "comments": {"thread": {}}}
        with patch.object(docs.Docs, "tool", return_value={"structuredContent": {"content": {
                "commentsViewMode": "COMMENTS_VIEW_MODE_OMITTED"}}}), \
             patch.object(docs.opener, "open", return_value=Reply(doc)) as send:
            result = docs.read_document("dummy", {"documentId": "fixture", "commentsIncluded": True})
        self.assertIn("COMMENTS_VIEW_MODE_INCLUDED", send.call_args.args[0].full_url)
        self.assertEqual(result["structuredContent"]["content"], doc)

    def test_write_requires_saved_suggestion(self):
        params = self.args("suggest", '[{"insertText":{"location":{"index":1},"text":"A"}}]')
        for result in ({"commentUpdateState": "ALL_FAILED_UNKNOWN_REASON"},
                       {"commentUpdateState": "ALL_SAVED", "suggestionResponses": [{}]}):
            with patch.object(docs.opener, "open", return_value=Reply(result)), self.assertRaises(ValueError):
                docs.write_document("dummy", params)

    def args(self, command, content, **fields):
        args = argparse.Namespace(command=command, document="https://docs.google.com/document/d/fixture/edit",
                                  revision="rev1", **fields)
        with patch("sys.stdin", io.StringIO(content)):
            return docs.update_args(args)

    def test_suggest(self):
        change = [{"insertText": {"location": {"index": 1}, "text": "проверка"}}]
        result = self.args("suggest", json.dumps(change))
        self.assertEqual(result["writeControl"], {"writeMode": "SUGGEST", "requiredRevisionId": "rev1"})
        self.assertEqual(result["requests"], change)
        with self.assertRaises(ValueError):
            self.args("suggest", '[{"acceptSuggestion": {}}]')

    def test_comment_and_reply(self):
        result = self.args("comment", "Вопрос", start=1, end=3, tab="t.0")
        self.assertEqual(result["requests"][0]["insertComment"]["range"]["endIndex"], 3)
        for is_suggestion, key in [(False, "commentId"), (True, "suggestionId")]:
            request = self.args("reply", "Ответ", thread="thread1", suggestion=is_suggestion)
            self.assertEqual(request["requests"][0]["addCommentReply"][key], "thread1")
        with self.assertRaises(ValueError):
            self.args("comment", "Вопрос", start=4, end=2, tab="t.0")

    def test_copy_is_private_in_root(self):
        info = {"id": "copy1", "name": "Копия", "permissions": [{"type": "user", "role": "owner"}]}
        none = Reply({"files": []})
        with patch.object(docs.opener, "open", side_effect=[none, Reply({"id": "copy1"}), Reply(info)]) as send:
            result = docs.copy_document("dummy", "https://docs.google.com/document/d/fixture/edit", "Копия")
        first = send.call_args_list[1].args[0]
        self.assertIn("/files/fixture/copy", first.full_url)
        self.assertEqual(json.loads(first.data), {"name": "Копия", "parents": ["root"]})
        self.assertEqual(result["url"], "https://docs.google.com/document/d/copy1/edit")
        public = dict(info, permissions=[{"type": "anyone", "role": "reader"}])
        with patch.object(docs.opener, "open", side_effect=[Reply({"files": []}), Reply({"id": "copy1"}),
                                                            Reply(public)]), \
             self.assertRaises(ValueError):
            docs.copy_document("dummy", "https://docs.google.com/document/d/fixture/edit", "Копия")

    def test_share_adds_one_person_without_email(self):
        owner = {"type": "user", "role": "owner", "emailAddress": "owner@example.org"}
        guest = {"type": "user", "role": "writer", "emailAddress": "Guest@example.org"}
        replies = [Reply({"name": "Копия", "permissions": [owner]}), Reply({"id": "p1"}),
                   Reply({"name": "Копия", "permissions": [owner, guest]})]
        with patch.object(docs.opener, "open", side_effect=replies) as send:
            result = docs.share_document("dummy", "fixture", "guest@example.org", "writer")
        created = send.call_args_list[1].args[0]
        self.assertIn("/files/fixture/permissions?sendNotificationEmail=false", created.full_url)
        self.assertEqual(json.loads(created.data), {"type": "user", "role": "writer", "emailAddress": "guest@example.org"})
        self.assertEqual(result["open"], [])
        with patch.object(docs.opener, "open", side_effect=[Reply({"permissions": [owner, guest]})]) as send:
            result = docs.share_document("dummy", "fixture", "guest@example.org", "reader")
        self.assertEqual(send.call_count, 1)
        self.assertIn("уже есть", result["note"])
        with patch.object(docs.opener, "open", side_effect=[Reply({"permissions": [owner]}), Reply({"id": "p1"}),
                                                            Reply({"permissions": [owner]})]), \
             self.assertRaises(ValueError):
            docs.share_document("dummy", "fixture", "guest@example.org", "writer")

    def test_copy_refuses_second_copy_with_same_name(self):
        found = Reply({"files": [{"id": "copy1", "name": "Копия «Д'Артаньян»"}]})
        with patch.object(docs.opener, "open", side_effect=[found]) as send, \
             self.assertRaisesRegex(ValueError, "copy1/edit"):
            docs.copy_document("dummy", "fixture", "Копия «Д'Артаньян»")
        self.assertEqual(send.call_count, 1)
        self.assertIn("%5C%27", send.call_args.args[0].full_url)  # кавычка в имени экранирована
        info = {"id": "copy2", "permissions": []}
        with patch.object(docs.opener, "open", side_effect=[Reply({"id": "copy2"}), Reply(info)]):
            result = docs.copy_document("dummy", "fixture", "Копия", allow_duplicate=True)
        self.assertEqual(result["id"], "copy2")

    def test_copy_explains_disabled_drive_api(self):
        body = io.BytesIO(b'{"error": {"errors": [{"reason": "accessNotConfigured"}]}}')
        error = docs.HTTPError("https://www.googleapis.com/drive/v3/files/x/copy", 403, "Forbidden", Message(), body)
        with patch.object(docs.opener, "open", side_effect=error), self.assertRaisesRegex(ValueError, "Drive API"):
            docs.copy_document("dummy", "fixture", "Копия")

    def test_account_url_accepted(self):
        for url in ("https://docs.google.com/document/u/0/d/fixt-1/edit",
                    "https://docs.google.com/document/u/2/d/fixt-1",
                    "https://docs.google.com/document/d/fixt-1/edit?tab=t.0"):
            self.assertEqual(docs.document_id(url), "fixt-1")

    def test_mangled_stdin_rejected_and_text_file_used(self):
        # Так приходит «Привет, мир» из чистого PowerShell 5.1 ($OutputEncoding = us-ascii).
        with patch("sys.stdin", io.StringIO("\ufeff??????, ???\n")), self.assertRaisesRegex(ValueError, "--text-file"):
            docs.input_text(argparse.Namespace(text_file=None))
        for fine in ("What?? Really?", "Ответ?", "?"):
            self.assertFalse(docs.looks_mangled(fine), fine)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "reply.txt"
            path.write_text("Привет, мир", encoding="utf-8")
            request = self.args("reply", "", thread="t1", suggestion=False, text_file=str(path))
        self.assertEqual(request["requests"][0]["addCommentReply"]["post"]["content"], "Привет, мир")

    def doc_with_reply(self, text, me=True):
        reply = {"postId": "p2", "content": text, "author": {"displayName": "Владелец", "me": me}}
        thread = {"commentId": "t1", "headPost": {"postId": "p1", "content": "Вопрос", "author": {}},
                  "replies": [reply], "status": "OPEN"}
        return {"commentsViewMode": "COMMENTS_VIEW_MODE_INCLUDED", "comments": [thread]}

    def test_reply_is_not_duplicated(self):
        params = self.args("reply", "Ответ", thread="t1", suggestion=False)
        with patch.object(docs.opener, "open", side_effect=[Reply(self.doc_with_reply("Ответ"))]) as send, \
             self.assertRaisesRegex(ValueError, "--allow-duplicate"):
            docs.write_once("dummy", params)
        self.assertEqual(send.call_count, 1)  # записи не было
        saved = {"commentUpdateState": "ALL_SAVED"}
        replies = [Reply(self.doc_with_reply("Ответ", me=False)), Reply(saved), Reply(self.doc_with_reply("Ответ"))]
        with patch.object(docs.opener, "open", side_effect=replies) as send:
            result = docs.write_once("dummy", params)
        self.assertIn(":batchUpdate", send.call_args_list[1].args[0].full_url)
        self.assertEqual(result["verified"], {"postId": "p2", "author": {"displayName": "Владелец", "me": True}})
        with patch.object(docs.opener, "open", side_effect=[Reply(saved), Reply(self.doc_with_reply("Ответ"))]):
            self.assertEqual(docs.write_once("dummy", params, allow_duplicate=True)["verified"]["postId"], "p2")

    def test_reply_to_unknown_thread_is_refused(self):
        params = self.args("reply", "Ответ", thread="missing", suggestion=False)
        with patch.object(docs.opener, "open", side_effect=[Reply(self.doc_with_reply("x"))]), \
             self.assertRaisesRegex(ValueError, "missing"):
            docs.write_once("dummy", params)

    def test_google_error_text_is_shown(self):
        def error(body, code=400):
            return docs.HTTPError("https://example.com", code, "Bad Request", Message(), io.BytesIO(body))
        self.assertEqual(docs.google_error(error(b'{"error": {"code": 400, "message": "Invalid requests[0]"}}')),
                         "Invalid requests[0]")
        self.assertIn("login", docs.google_error(error(b'{"error": "invalid_grant"}')))
        self.assertEqual(docs.google_error(error(b"<html>")), "Bad Request")

    def test_store_keeps_previous_login_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            self.assertEqual(docs_auth.find_store(base, {}), base / docs_auth.STORE_NAME)
            (base / "old-client-docs").mkdir()
            (base / "old-client-docs" / "oauth-session").write_bytes(b"x")
            self.assertEqual(docs_auth.find_store(base, {}), base / "old-client-docs")
            (base / docs_auth.STORE_NAME).mkdir()
            (base / docs_auth.STORE_NAME / "oauth-session").write_bytes(b"x")
            self.assertEqual(docs_auth.find_store(base, {}), base / docs_auth.STORE_NAME)
            self.assertEqual(docs_auth.find_store(base, {"GOOGLE_DOCS_STORE": folder}), base)

    def test_auth_failures_are_explained(self):
        with patch.object(docs_auth.os, "name", "nt"), patch.object(
                docs_auth.subprocess, "run", side_effect=docs_auth.subprocess.CalledProcessError(1, "powershell")), \
             self.assertRaisesRegex(ValueError, "DPAPI"):
            docs_auth.dpapi(b"x", decrypt=True)
        with patch.object(docs_auth.os, "name", "nt"), patch.object(
                docs_auth.subprocess, "run", side_effect=docs_auth.subprocess.TimeoutExpired("powershell", 15)), \
             self.assertRaisesRegex(ValueError, "DPAPI"):
            docs_auth.dpapi(b"x")
        with tempfile.TemporaryDirectory() as folder:
            client = Path(folder) / "web.json"
            client.write_text(json.dumps({"web": {"client_id": "test"}}))
            with self.assertRaisesRegex(ValueError, "Desktop app"):
                docs_auth.login(client)

    def test_reject_foreign_url_and_server_error(self):
        with self.assertRaises(ValueError):
            docs.document_id("https://example.com/document/d/fixture/edit")
        with self.assertRaises(ValueError):
            docs.get_result({"error": {"message": "stale revision"}})
        with self.assertRaises(ValueError):
            docs.get_result({"result": {"isError": True, "content": []}})


if __name__ == "__main__":
    unittest.main()
