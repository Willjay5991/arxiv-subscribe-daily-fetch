import contextlib
import datetime as dt
import io
import json
import poplib
import ssl
import tempfile
import unittest
from email.header import Header
from pathlib import Path
from unittest.mock import patch

import arxiv_digest as digest
import mail_source as mail
from test_arxiv_digest import sample_overview


DAY = dt.date(2026, 9, 6)
SUBJECT = "cs daily Subj-class mailing 200081 201"


def message(subject=SUBJECT, received="Sat, 5 Sep 2026 18:00:00 +0000", paper_id="2609.00002", abstract=True):
    headers = f"Subject: {subject}\r\nDate: Sat, 5 Sep 2026 12:00:00 +0000\r\n"
    if received:
        headers += f"Received: from sender by mail.nwpu.edu.cn; {received}\r\n"
    body = (
        f"arXiv:{paper_id}\r\nDate: Sat, 5 Sep 2026 12:00:00 GMT\r\n\r\n"
        "Title: Transfer Learning\r\nAuthors: Ada Lovelace and Alan Turing\r\nCategories: cs.LG\r\n"
    )
    if abstract:
        body += "\\\\\r\nA transfer learning method.\r\n"
    body += f"\\\\ ( https://arxiv.org/abs/{paper_id} , 100kb)\r\n"
    return (headers + "\r\n" + body).encode()


class FakePOP:
    """Only the allowed protocol operations are implemented; DELE would fail."""
    def __init__(self, messages, top=True, uidl=True, auth_error=False, user_error=False, fail_retr=None):
        self.messages = messages
        self.has_top = top
        self.has_uidl = uidl
        self.auth_error = auth_error
        self.user_error = user_error
        self.fail_retr = fail_retr
        self.top_calls = []
        self.retr_calls = []
        self.closed = False

    def user(self, username):
        if self.user_error:
            raise poplib.error_proto("unknown user")

    def pass_(self, password):
        if self.auth_error:
            raise poplib.error_proto("server echoed private-user PRIVATE_PASSWORD")

    def uidl(self):
        if not self.has_uidl:
            raise poplib.error_proto("unsupported")
        return b"+OK", [f"{i} {uid}".encode() for i, (uid, _) in enumerate(self.messages, 1)], 0

    def list(self):
        return b"+OK", [f"{i} {len(raw)}".encode() for i, (_, raw) in enumerate(self.messages, 1)], 0

    def top(self, number, count):
        self.top_calls.append(number)
        if not self.has_top:
            raise poplib.error_proto("unsupported")
        return b"+OK", self.messages[number - 1][1].split(b"\r\n\r\n")[0].split(b"\r\n"), 0

    def retr(self, number):
        self.retr_calls.append(number)
        if number == self.fail_retr:
            raise OSError("connection dropped PRIVATE_PASSWORD")
        return b"+OK", self.messages[number - 1][1].rstrip(b"\r\n").split(b"\r\n"), 0

    def quit(self):
        self.closed = True

    def close(self):
        self.closed = True


class POPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name)
        self.settings = dict(mail.DEFAULTS)
        self.store = mail.MailStore(self.output, self.settings, "private-user")
        self.addCleanup(self.store.close)
        self.stdout = io.StringIO()
        self.redirect = contextlib.redirect_stdout(self.stdout)
        self.redirect.__enter__()
        self.addCleanup(self.redirect.__exit__, None, None, None)

    def fetch(self, client, day=DAY):
        with patch("mail_source.poplib.POP3_SSL", return_value=client) as constructor:
            paths = self.store.fetch(self.settings, "private-user", "PRIVATE_PASSWORD", day)
        kwargs = constructor.call_args.kwargs
        self.assertTrue(kwargs["context"].check_hostname)
        self.assertEqual(kwargs["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(client.closed)
        return paths

    def test_header_decoding_and_received_timezone_precedence(self):
        subject = Header("cs\u00a0daily  Subj-class mailing 200081 201  ", "utf-8").encode()
        self.assertEqual(mail.header_metadata(message(subject)), (SUBJECT, "2026-09-06", "Received"))
        raw = b"Received: malformed\r\n" + message()
        self.assertEqual(mail.header_metadata(raw)[1:], ("2026-09-06", "Received"))
        self.assertEqual(mail.header_metadata(message(received=None))[1:], ("2026-09-05", "Date"))
        self.assertIsNone(mail.header_metadata(b"Subject: no dates\r\n\r\n")[1])

    def test_incremental_scan_old_date_does_not_stop_and_backfill(self):
        messages = [("today1", message()), ("old", message(received="Thu, 3 Sep 2026 10:00:00 +0800")),
                    ("today2", message(paper_id="2609.00003")), ("noise", message("Re: " + SUBJECT))]
        first = FakePOP(messages)
        paths = self.fetch(first)
        self.assertEqual(len(paths), 2)
        self.assertEqual(first.top_calls, [1, 2, 3, 4])
        self.assertEqual(first.retr_calls, [1, 3])
        # Message numbers may change, but UIDL remains stable.
        second = FakePOP(list(reversed(messages)))
        self.assertEqual(set(self.fetch(second)), set(paths))
        self.assertEqual(second.top_calls, [])
        self.assertEqual(second.retr_calls, [])
        backfill = FakePOP(messages)
        self.assertEqual(len(self.fetch(backfill, dt.date(2026, 9, 3))), 1)
        self.assertEqual(backfill.top_calls, [])
        self.assertEqual(backfill.retr_calls, [2])
        newer = FakePOP(messages + [("new", message(paper_id="2609.00004"))])
        self.assertEqual(len(self.fetch(newer)), 3)
        self.assertEqual(newer.top_calls, [5])

    def test_top_and_uidl_fallbacks(self):
        rows = [("one", message()), ("noise", message("Other"))]
        first = FakePOP(rows, top=False, uidl=False)
        paths = self.fetch(first)
        self.assertEqual(len(paths), 1)
        self.assertEqual(first.top_calls, [1])
        self.assertEqual(first.retr_calls, [1, 2])
        second = FakePOP(rows, uidl=False)
        self.assertEqual(self.fetch(second), paths)
        self.assertEqual(second.top_calls, [1, 2])
        self.assertEqual(second.retr_calls, [1])

    def test_subject_matches_prefix_and_optional_wildcard(self):
        pattern = "cs daily Subj-class mailing"
        self.assertTrue(mail.subject_matches("cs daily Subj-class mailing 100041 201", pattern))
        self.assertTrue(mail.subject_matches("cs daily Subj-class mailing 200081 201", pattern + "*"))
        self.assertTrue(mail.subject_matches(pattern, pattern))
        self.assertFalse(mail.subject_matches("cs daily Subj-class mailingXYZ 201", pattern))
        self.assertFalse(mail.subject_matches("Re: cs daily Subj-class mailing 200081 201", pattern))

    def test_subject_prefix_matches_varying_sequence_numbers(self):
        rows = [
            ("a", message("cs daily Subj-class mailing 100041 201", paper_id="2609.00002")),
            ("b", message("cs daily Subj-class mailing 100081 201", paper_id="2609.00003")),
            ("c", message("cs daily Subj-class mailing 200081 201", paper_id="2609.00004")),
            ("noise", message("cs daily Subj-class mailingXYZ 100081 201")),
        ]
        paths = self.fetch(FakePOP(rows))
        self.assertEqual(len(paths), 3)

    def test_without_uidl_identical_headers_do_not_hide_distinct_bodies(self):
        rows = [("a", message()), ("b", message(paper_id="2609.00003"))]
        paths = self.fetch(FakePOP(rows, uidl=False))
        self.assertEqual(len(paths), 2)
        self.assertEqual(len(digest.merge_papers(paths)), 2)

    def test_auth_failure_does_not_expose_credentials(self):
        client = FakePOP([], auth_error=True)
        with self.assertRaises(mail.MailError) as error:
            self.fetch(client)
        self.assertTrue(client.closed)
        self.assertIn("密码", str(error.exception))
        self.assertNotIn("PRIVATE_PASSWORD", str(error.exception))
        self.assertNotIn("private-user", str(error.exception))

    def test_username_failure_is_distinguished_without_leaking_credentials(self):
        client = FakePOP([], user_error=True)
        with self.assertRaises(mail.MailError) as error:
            self.fetch(client)
        self.assertIn("登录名", str(error.exception))
        self.assertNotIn("PRIVATE_PASSWORD", str(error.exception))
        self.assertNotIn("private-user", str(error.exception))

    def test_interrupted_download_reuses_completed_downloads(self):
        rows = [("one", message()), ("two", message(paper_id="2609.00003"))]
        client = FakePOP(rows, fail_retr=2)
        with self.assertRaises(mail.MailError) as error:
            self.fetch(client)
        self.assertNotIn("PRIVATE_PASSWORD", str(error.exception))
        retry = FakePOP(rows)
        self.assertEqual(len(self.fetch(retry)), 2)
        self.assertEqual(retry.top_calls, [])
        self.assertEqual(retry.retr_calls, [2])

    def test_merge_prefers_abstract_and_handles_versions(self):
        paths = self.fetch(FakePOP([("a", message(abstract=False)), ("b", message(paper_id="2609.00002v2"))]))
        papers = digest.merge_papers(paths)
        self.assertEqual(len(papers), 1)
        self.assertEqual(papers[0].abstract, "A transfer learning method.")

    def test_certificate_failure_is_clear(self):
        with patch("mail_source.poplib.POP3_SSL", side_effect=ssl.SSLCertVerificationError("invalid")):
            with self.assertRaisesRegex(mail.MailError, "证书验证失败"):
                self.store.fetch(self.settings, "private-user", "PRIVATE_PASSWORD", DAY)


class MailPipelineTests(unittest.TestCase):
    def test_success_skip_config_change_force_and_failed_api_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "topics.json"
            config = json.loads(Path(__file__).resolve().parents[1].joinpath("topics.json").read_text(encoding="utf-8"))
            config_path.write_text(json.dumps(config), encoding="utf-8")
            args = ["--fetch-mail", "--date", "2026-09-06", "--config", str(config_path), "--output-dir", str(root)]
            response = [{"arxiv_id": "2609.00002", "relevance_score": 90,
                         **{field: "中文测试概要" for field in digest.SUMMARY_FIELDS}}]
            rows = [("first", message())]
            with patch.dict("os.environ", {"ARXIV_MAIL_USER": "private-user", "ARXIV_MAIL_PASSWORD": "PRIVATE_PASSWORD", "DEEPSEEK_API_KEY": "TEST_KEY"}), \
                 patch("mail_source.poplib.POP3_SSL", side_effect=lambda *a, **k: FakePOP(rows)), \
                 patch("arxiv_digest.rank_with_deepseek", return_value=response) as model, \
                 patch("arxiv_digest.generate_overview", side_effect=lambda featured, config, key: sample_overview(digest.overview_sources(featured))) as overview_model, \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                model.side_effect = digest.DigestError("API failed")
                self.assertEqual(digest.main(args), 2)
                self.assertFalse((root / "2026-09-06.md").exists())
                self.assertEqual(len(list(root.rglob("*.eml"))), 1)
                model.side_effect = None
                self.assertEqual(digest.main(args), 0)
                self.assertEqual(model.call_count, 2)
                self.assertEqual(overview_model.call_count, 1)
                self.assertIn("本期研究总览", (root / "2026-09-06.md").read_text(encoding="utf-8"))
                self.assertIn("abstract = {A transfer learning method.}", (root / "2026-09-06.bib").read_text(encoding="utf-8"))
                # Completion records created before overview support must not skip regeneration.
                store = mail.MailStore(root, dict(mail.DEFAULTS), "private-user")
                try:
                    store.db.execute("UPDATE completed SET fingerprint='legacy-without-overview'")
                    store.db.commit()
                finally:
                    store.close()
                self.assertEqual(digest.main(args), 0)
                self.assertEqual(model.call_count, 3)
                self.assertEqual(overview_model.call_count, 2)
                self.assertEqual(digest.main(args), 0)
                self.assertEqual(model.call_count, 3)
                self.assertEqual(overview_model.call_count, 2)
                config["selection"]["featured_count"] = 9
                config_path.write_text(json.dumps(config), encoding="utf-8")
                self.assertEqual(digest.main(args), 0)
                self.assertEqual(model.call_count, 4)
                self.assertEqual(overview_model.call_count, 3)
                self.assertEqual(digest.main(args + ["--force"]), 0)
                self.assertEqual(model.call_count, 5)
                self.assertEqual(overview_model.call_count, 4)
                # Missing or edited output must never be silently skipped.
                (root / "2026-09-06.bib").write_text("changed", encoding="utf-8")
                self.assertEqual(digest.main(args), 0)
                self.assertEqual(model.call_count, 6)
                self.assertEqual(overview_model.call_count, 5)
                for path in root.rglob("*"):
                    if path.is_file():
                        self.assertNotIn(b"PRIVATE_PASSWORD", path.read_bytes())
                        self.assertNotIn(b"TEST_KEY", path.read_bytes())

    def test_empty_mailbox_preserves_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "2026-09-06.md"
            report.write_text("existing", encoding="utf-8")
            with patch("mail_source.credentials", return_value=("u", "p")), \
                 patch("arxiv_digest.credentials", return_value=("u", "p")), \
                 patch("mail_source.poplib.POP3_SSL", return_value=FakePOP([])), \
                 patch("arxiv_digest.rank_with_deepseek") as model, contextlib.redirect_stdout(io.StringIO()):
                result = digest.main(["--fetch-mail", "--date", "2026-09-06", "--output-dir", str(root)])
            self.assertEqual(result, 0)
            self.assertEqual(report.read_text(encoding="utf-8"), "existing")
            model.assert_not_called()

    def test_network_dry_run_saves_mail_but_does_not_complete_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("arxiv_digest.credentials", return_value=("u", "p")), \
                 patch("mail_source.poplib.POP3_SSL", return_value=FakePOP([("a", message())])), \
                 patch("arxiv_digest.rank_with_deepseek") as model, contextlib.redirect_stdout(io.StringIO()):
                result = digest.main(["--fetch-mail", "--dry-run", "--date", "2026-09-06", "--output-dir", str(root)])
            self.assertEqual(result, 0)
            self.assertEqual(len(list(root.rglob("*.eml"))), 1)
            self.assertFalse(list(root.glob("*.md")))
            model.assert_not_called()
            store = mail.MailStore(root, dict(mail.DEFAULTS), "u")
            try:
                self.assertEqual(store.db.execute("SELECT COUNT(*) FROM completed").fetchone()[0], 0)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
