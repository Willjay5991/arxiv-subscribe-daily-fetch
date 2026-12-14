import http.client
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import arxiv_digest as digest  # noqa: E402
import mail_source as mail  # noqa: E402
import research_overview as overview  # noqa: E402


def sample_overview(sources):
    """A valid model-shaped response for deterministic report tests."""
    source_ids = [source["arxiv_id"] for source in sources]
    supported = [source["arxiv_id"] for source in sources if source["abstract"]]
    return {
        "headline": {"text": "本期关注跨域泛化中的迁移学习方法。", "paper_ids": source_ids},
        "papers": [
            {"arxiv_id": source["arxiv_id"], "themes": ["迁移学习"],
             "modalities": ["未明确"], "tasks": ["泛化评估"]}
            for source in sources
        ],
        "methods": ([{"text": "论文以迁移学习缓解分布差异。", "paper_ids": supported}] if supported else []),
        "contributions": ([{"text": "摘要报告了方法设定，具体比较应回到原文核验。", "paper_ids": supported}] if supported else []),
        "leads": ([{"idea": "检验跨域迁移稳定性", "reason": "与领域自适应主线相关", "next_step": "在统一数据划分下比较基线", "paper_ids": supported}] if supported else []),
        "reading_order": [{"arxiv_id": identity, "purpose": "核对方法设定和实验边界"} for identity in source_ids[:3]],
    }


class ArxivDigestTests(unittest.TestCase):
    def config(self):
        return {
            "selection": {"preselect_limit": 80, "featured_count": 1, "watchlist_count": 1},
            "deepseek": {"api_base": "https://example.invalid", "model": "test", "batch_size": 2, "retries": 0},
            "core_terms": [{"label": "迁移学习", "weight": 10, "phrases": ["transfer learning"]}],
            "bonus_terms": [{"label": "世界模型", "weight": 5, "phrases": ["world model"], "requires_any": ["transfer"]}],
            "exclude_terms": ["medical imaging"],
        }

    def sample(self, arxiv_id="2609.00002", title="Transfer Learning"):
        return digest.Paper(arxiv_id, title, "Ada Lovelace and Alan Turing", "cs.LG", "A transfer learning method.", f"https://arxiv.org/abs/{arxiv_id}")

    def test_rule_score_requires_context_and_excludes(self):
        paper = self.sample()
        scored = digest.score_paper(paper, self.config())
        self.assertGreater(scored.rule_score, 0)
        world_only = digest.Paper("2609.00003", "World model", "A", "cs.AI", "A world model for games.", "https://arxiv.org/abs/2609.00003")
        self.assertEqual(digest.score_paper(world_only, self.config()).rule_score, 0)
        excluded = digest.Paper("2609.00004", "Transfer Learning", "A", "cs.CV", "Medical imaging transfer learning.", "https://arxiv.org/abs/2609.00004")
        self.assertEqual(digest.score_paper(excluded, self.config()).rule_score, 0)

    def test_parse_fixture_email(self):
        fixture = Path(__file__).resolve().parents[1] / "cs daily Subj-class mailing 200081 201.eml"
        if not fixture.exists():
            self.skipTest("local mail fixture is not available")
        report_date, papers = digest.parse_arxiv_email(fixture)
        self.assertEqual(report_date, date(2026, 9, 2))
        self.assertEqual(len(papers), 784)
        self.assertTrue(all(paper.arxiv_id and paper.title and paper.url for paper in papers))
        # arXiv replacement notices do not carry abstracts in the source mail.
        self.assertEqual(sum(bool(paper.abstract) for paper in papers), 528)

    def test_report_and_bibtex_are_written(self):
        config = self.config()
        config["selection"]["featured_count"] = 2
        candidate_one = self.sample()
        candidate_one.abstract = "A transfer learning method. It works when x < y."
        candidate_two = self.sample("2609.00003", "Transfer Learning with World Models")
        candidate_two.abstract = ""
        watchlist_paper = self.sample("2609.00004", "Another Transfer Learning Method")
        candidates = [candidate_one, candidate_two, watchlist_paper]
        ranked = [
            {"arxiv_id": candidate_one.arxiv_id, "relevance_score": 81, "semantic_reason": "直接相关", "problem": "问题", "method": "方法", "results": "结果", "relevance": "相关"},
            {"arxiv_id": candidate_two.arxiv_id, "relevance_score": 65, "semantic_reason": "次相关", "problem": "问题", "method": "方法", "results": "结果", "relevance": "相关"},
            {"arxiv_id": watchlist_paper.arxiv_id, "relevance_score": 60, "semantic_reason": "次相关"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            featured, _ = digest.report_selection(candidates, ranked, config)
            markdown, bib = digest.write_reports(
                date(2026, 9, 2), candidates, ranked, config, Path(directory),
                overview=sample_overview(digest.overview_sources(featured)),
            )
            content = markdown.read_text(encoding="utf-8")
            self.assertIn("本期研究总览", content)
            self.assertLess(content.index("本期研究总览"), content.index("重点阅读"))
            self.assertIn("研究主题分布", content)
            self.assertIn("与你科研相关的研究线索", content)
            self.assertIn("重点阅读", content)
            self.assertIn("观察项", content)
            featured_content, watchlist_content = content.split("## 重点阅读\n", 1)[1].split("## 观察项\n", 1)
            first_entry, second_entry = featured_content.split("### 2. ", 1)
            self.assertIn("- **原始摘要**: A transfer learning method. It works when x &lt; y.", first_entry)
            self.assertIn("- **原始摘要**: 邮件未提供摘要", second_entry)
            self.assertIn(watchlist_paper.title, watchlist_content)
            self.assertNotIn("**原始摘要**", watchlist_content)
            bib_content = bib.read_text(encoding="utf-8")
            self.assertIn("@article{arXiv_2609_00002", bib_content)
            self.assertIn(f"abstract = {{{candidate_one.abstract}}}", bib_content)
            self.assertIn("abstract = {}", bib_content)
            self.assertEqual(bib_content.count("@article{"), 2)

    def test_overview_rejects_wrong_references_and_handles_missing_abstract(self):
        papers = [self.sample(), digest.Paper("2609.00003", "Title-only Transfer", "A", "cs.LG", "", "https://arxiv.org/abs/2609.00003")]
        sources = digest.overview_sources([(paper, {"relevance_score": 80}) for paper in papers])
        data = sample_overview(sources)
        overview.validate_overview(data, sources)
        markdown = overview.render_overview(data, sources)
        self.assertIn("摘要缺失", markdown)
        self.assertIn("迁移学习 2 篇", markdown)
        invalid = sample_overview(sources)
        invalid["methods"][0]["paper_ids"] = ["2609.00003"]
        with self.assertRaises(ValueError):
            overview.validate_overview(invalid, sources)
        invalid = sample_overview(sources)
        invalid["headline"]["paper_ids"] = ["9999.00001"]
        with self.assertRaises(ValueError):
            overview.validate_overview(invalid, sources)

    def test_overview_for_all_title_only_and_empty_selection(self):
        title_only = digest.Paper("2609.00002", "Transfer Learning", "A", "cs.LG", "", "https://arxiv.org/abs/2609.00002")
        sources = digest.overview_sources([(title_only, {"relevance_score": 80})])
        data = sample_overview(sources)
        overview.validate_overview(data, sources)
        self.assertIn("无法归纳方法", overview.render_overview(data, sources))
        self.assertIn("暂无可总结内容", overview.render_overview(None, []))

    @patch("arxiv_digest._deepseek_request")
    def test_generate_overview_validates_before_returning(self, request):
        featured = [(self.sample(), {"relevance_score": 90, **{field: "中文概要" for field in digest.SUMMARY_FIELDS}})]
        sources = digest.overview_sources(featured)
        request.return_value = sample_overview(sources)
        result = digest.generate_overview(featured, self.config(), "secret")
        self.assertEqual(result, request.return_value)
        sent = request.call_args.args[0]["messages"][1]["content"]
        self.assertIn("A transfer learning method.", sent)
        request.return_value = {"headline": {"text": "错误", "paper_ids": ["9999.00001"]}}
        with self.assertRaises(digest.DigestError):
            digest.generate_overview(featured, self.config(), "secret")

    @patch("arxiv_digest.generate_overview", side_effect=digest.DigestError("总览失败"))
    @patch("arxiv_digest.rank_with_deepseek")
    def test_overview_failure_does_not_overwrite_existing_report(self, rank, generate):
        candidate = digest.score_paper(self.sample(), self.config())
        rank.return_value = [{"arxiv_id": candidate.arxiv_id, "relevance_score": 90,
                              **{field: "中文概要" for field in digest.SUMMARY_FIELDS}}]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            existing = output / "2026-09-02.md"
            existing.write_text("旧日报", encoding="utf-8")
            with patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-only-key"}):
                with self.assertRaisesRegex(digest.DigestError, "总览失败"):
                    digest.complete_reports(date(2026, 9, 2), [candidate], self.config(), output, None)
            self.assertEqual(existing.read_text(encoding="utf-8"), "旧日报")
            self.assertTrue(list((output / ".cache" / "overview").rglob("ranked.json")))

    @patch("arxiv_digest._deepseek_request")
    def test_deepseek_response_is_checked(self, request):
        request.return_value = {"papers": [{"arxiv_id": "2609.00002", "relevance_score": 90, "semantic_reason": "直接研究迁移学习", "problem": "解决跨域问题", "method": "使用适应方法", "results": "取得更好结果", "relevance": "契合你的主题"}]}
        results = digest.rank_with_deepseek([self.sample()], self.config(), "secret")
        self.assertEqual(results[0]["arxiv_id"], "2609.00002")
        request.return_value = {"papers": []}
        with self.assertRaises(digest.DigestError):
            digest.rank_with_deepseek([self.sample()], self.config(), "secret")

    def test_model_response_requires_chinese_summary_fields(self):
        valid = {"papers": [{"arxiv_id": "2609.00002", "relevance_score": 90, "semantic_reason": "直接相关", "problem": "研究问题", "method": "研究方法", "results": "实验结果", "relevance": "主题相关"}]}
        digest.validate_model_response(valid, {"2609.00002"})
        valid["papers"][0]["method"] = "English only"
        with self.assertRaises(ValueError):
            digest.validate_model_response(valid, {"2609.00002"})

    def test_local_secret_files_and_environment_override(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            user_file, password_file, api_file = root / ".arxiv_mail_user", root / ".arxiv_mail_password", root / ".deepseek_api_key"
            user_file.write_text("\ufefflocal-user\n", encoding="utf-8")
            password_file.write_text("\ufefflocal-password\n", encoding="utf-8")
            api_file.write_text("\ufefflocal-api-key\n", encoding="utf-8")
            with patch.dict("os.environ", {"ARXIV_MAIL_USER": "", "ARXIV_MAIL_PASSWORD": "", "DEEPSEEK_API_KEY": ""}, clear=False):
                self.assertEqual(mail.credentials(user_file, password_file), ("local-user", "local-password"))
                self.assertEqual(digest._api_key(api_file), "local-api-key")
            with patch.dict("os.environ", {"ARXIV_MAIL_USER": "env-user", "ARXIV_MAIL_PASSWORD": "env-password", "DEEPSEEK_API_KEY": "env-api-key"}, clear=False):
                self.assertEqual(mail.credentials(user_file, password_file), ("env-user", "env-password"))
                self.assertEqual(digest._api_key(api_file), "env-api-key")

    @patch("arxiv_digest.time.sleep")
    @patch("arxiv_digest.urllib.request.urlopen")
    def test_incomplete_api_response_is_retried_without_traceback(self, urlopen, sleep):
        urlopen.side_effect = http.client.IncompleteRead(b"partial response")
        with self.assertRaises(digest.DigestError) as context:
            digest._deepseek_request({}, "secret", "https://example.invalid", 1, {"2609.00002"})
        self.assertIn("DeepSeek 调用失败", str(context.exception))
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(1)


if __name__ == "__main__":
    unittest.main()
