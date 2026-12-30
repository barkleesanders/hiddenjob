import argparse
import importlib.util
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

SPEC = importlib.util.spec_from_file_location("hiddenjob", Path(__file__).parents[1] / "hiddenjob.py")
hiddenjob = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hiddenjob)


class HiddenjobTests(unittest.TestCase):
    def test_perm_like_marker_classification(self):
        result = hiddenjob.classify("Minimum Requirements. Foreign equivalent accepted. Please send resumes. Job duties include system design.")
        self.assertEqual(result["classification"], "perm-like")
        self.assertGreaterEqual(result["perm_score"], 5)


    def test_normal_job_is_not_visa_classified(self):
        result = hiddenjob.classify("Build reliable services with a collaborative engineering team.")
        self.assertEqual(result["classification"], "unclassified")


    def test_sitemap_leaf_and_index_parsing(self):
        children, leaves = hiddenjob.sitemap_entries("<sitemapindex><sitemap><loc>https://example.test/jobs.xml</loc></sitemap></sitemapindex>")
        self.assertEqual(children, ["https://example.test/jobs.xml"]); self.assertFalse(leaves)
        children, leaves = hiddenjob.sitemap_entries("<urlset><url><loc>https://example.test/jobs/1</loc></url></urlset>")
        self.assertFalse(children); self.assertEqual(leaves, ["https://example.test/jobs/1"])

    def test_ordinary_captcha_word_is_not_a_challenge(self):
        self.assertFalse(hiddenjob.is_challenge_page("This job describes a CAPTCHA accessibility option.".lower()))
        self.assertTrue(hiddenjob.is_challenge_page("<title>Just a moment...</title> cf-chl-xyz".lower()))

    def test_jobsnow_job_path_excludes_non_posting_page(self):
        pattern = r"^/jobs/\d+(?:[-/]|$)"
        self.assertIsNotNone(hiddenjob.re.search(pattern, "/jobs/640082644-software-engineer"))
        self.assertIsNone(hiddenjob.re.search(pattern, "/jobs/apply-by-mail"))

    def test_ats_dry_run_uses_private_profile_without_browser(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); profile = root / "profile.json"
            profile.write_text(json.dumps({"full_name":"Example Name","email":"example@example.test","phone":"+1-555-555-0100","resume_path":"/tmp/example.pdf"}))
            result = subprocess.run(["python3", str(Path(__file__).parents[1] / "ats_prefill.py"), "--url", "https://example.test/jobs/1", "--profile", str(profile), "--evidence-dir", str(root / "evidence"), "--dry-run"], text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(result.stdout)["outcome"], "planned")

    def test_read_url_list_accepts_hiddenjobs_jsonl_and_discards_other_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "hiddenjobs-urls.jsonl"
            path.write_text('{"url":"https://example.test/jobs/1","email":"private@example.test"}\n{"url":"https://example.test/jobs/2","description":"private text"}\n')
            self.assertEqual(hiddenjob.read_url_list(path), ["https://example.test/jobs/1", "https://example.test/jobs/2"])

    def test_sync_combines_inline_and_file_urls_without_duplicates(self):
        page = '<script type="application/ld+json">{"@type":"JobPosting","title":"Engineer","description":"Build services"}</script>'
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); (root / "config").mkdir(); config = root / "config" / "targets.json"; imports = root / "config" / "urls.jsonl"
            imports.write_text('{"url":"https://example.test/jobs/2","email":"private@example.test"}\n')
            config.write_text(json.dumps({"data_dir":"ledger", "sources":[{"name":"import", "urls":["https://example.test/jobs/1", "https://example.test/jobs/2"], "url_list_file":"urls.jsonl"}]}))
            args = argparse.Namespace(config=str(config), limit=10, max_sitemap_urls=10)
            with mock.patch.object(hiddenjob, "fetch", side_effect=lambda url: (page, url)) as fetch:
                self.assertEqual(hiddenjob.cmd_sync(args), 0)
            self.assertEqual(fetch.call_count, 2)
            con = sqlite3.connect(root / "ledger" / "hiddenjob.sqlite3")
            self.assertEqual(con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 2)

    def test_sync_honors_per_source_limit_override(self):
        page = '<h1>Engineer</h1><p>Build services</p>'
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); (root / "config").mkdir(); config = root / "config" / "targets.json"
            config.write_text(json.dumps({"data_dir": "ledger", "sources": [
                {"name": "deep", "limit": 3,
                 "urls": ["https://example.test/jobs/1", "https://example.test/jobs/2",
                          "https://example.test/jobs/3", "https://example.test/jobs/4"]},
                {"name": "shallow",
                 "urls": ["https://example.test/jobs/5", "https://example.test/jobs/6",
                          "https://example.test/jobs/7", "https://example.test/jobs/8"]},
            ]}))
            args = argparse.Namespace(config=str(config), limit=2, max_sitemap_urls=10)
            with mock.patch.object(hiddenjob, "fetch", side_effect=lambda url: (page, url)):
                self.assertEqual(hiddenjob.cmd_sync(args), 0)
            con = sqlite3.connect(root / "ledger" / "hiddenjob.sqlite3")
            deep = con.execute("SELECT COUNT(*) FROM jobs WHERE source='deep'").fetchone()[0]
            shallow = con.execute("SELECT COUNT(*) FROM jobs WHERE source='shallow'").fetchone()[0]
            self.assertEqual(deep, 3)
            self.assertEqual(shallow, 2)

    def test_sync_take_tail_selects_newest_candidates(self):
        # Publishers whose sitemap lists oldest-first (jobs.now numeric IDs
        # ascend with newness): take:"tail" must capture the newest, not oldest.
        page = '<h1>Engineer</h1><p>Build services</p>'
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); (root / "config").mkdir(); config = root / "config" / "targets.json"
            config.write_text(json.dumps({"data_dir": "ledger", "sources": [
                {"name": "oldest_first", "limit": 2, "take": "tail",
                 "urls": ["https://example.test/jobs/1", "https://example.test/jobs/2",
                          "https://example.test/jobs/3", "https://example.test/jobs/4"]},
            ]}))
            args = argparse.Namespace(config=str(config), limit=10, max_sitemap_urls=10)
            fetched_urls = []
            def fake_fetch(url):
                fetched_urls.append(url)
                return (page, url)
            with mock.patch.object(hiddenjob, "fetch", side_effect=fake_fetch):
                self.assertEqual(hiddenjob.cmd_sync(args), 0)
            self.assertEqual(fetched_urls,
                             ["https://example.test/jobs/3", "https://example.test/jobs/4"])

    def test_sync_skips_source_when_all_seeds_blocked(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); (root / "config").mkdir(); config = root / "config" / "targets.json"
            config.write_text(json.dumps({"data_dir": "ledger", "sources": [
                {"name": "flaky", "robots_url": "https://example.test/robots.txt",
                 "sitemap_fallback": "https://example.test/sitemap.xml", "job_url_pattern": "/jobs/"},
                {"name": "steady", "urls": ["https://example.test/jobs/9"]},
            ]}))
            page = '<h1>Engineer</h1><p>Build services</p>'
            args = argparse.Namespace(config=str(config), limit=10, max_sitemap_urls=10)
            def fake_fetch(url):
                if "robots.txt" in url:
                    raise hiddenjob.FetchBlocked("https://example.test/robots.txt: timed out")
                return (page, url)
            with mock.patch.object(hiddenjob, "fetch", side_effect=fake_fetch):
                self.assertEqual(hiddenjob.cmd_sync(args), 0)
            con = sqlite3.connect(root / "ledger" / "hiddenjob.sqlite3")
            self.assertEqual(con.execute("SELECT url FROM jobs").fetchone()[0], "https://example.test/jobs/9")

    def test_sync_uses_explicit_sitemap_urls_without_robots(self):
        sitemap = '<urlset><url><loc>https://example.test/jobs/1</loc></url><url><loc>https://example.test/about</loc></url></urlset>'
        page = '<h1>Engineer</h1><p>Build services</p>'
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); (root / "config").mkdir(); config = root / "config" / "targets.json"
            config.write_text(json.dumps({"data_dir":"ledger", "sources":[{"name":"sitemap-import", "sitemap_urls":["https://example.test/jobs.xml"], "job_url_pattern":"/jobs/"}]}))
            args = argparse.Namespace(config=str(config), limit=10, max_sitemap_urls=10)
            with mock.patch.object(hiddenjob, "fetch", side_effect=lambda url: (sitemap, url) if url.endswith(".xml") else (page, url)):
                self.assertEqual(hiddenjob.cmd_sync(args), 0)
            con = sqlite3.connect(root / "ledger" / "hiddenjob.sqlite3")
            self.assertEqual(con.execute("SELECT url FROM jobs").fetchone()[0], "https://example.test/jobs/1")

    def test_sync_still_rejects_source_with_no_urls_configured(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); (root / "config").mkdir(); config = root / "config" / "targets.json"
            config.write_text(json.dumps({"data_dir": "ledger", "sources": [{"name": "empty"}]}))
            args = argparse.Namespace(config=str(config), limit=10, max_sitemap_urls=10)
            with self.assertRaises(SystemExit):
                hiddenjob.cmd_sync(args)

    def test_ats_greenhouse_normalizes_postings(self):
        payload = {"jobs": [{"absolute_url": "https://job-boards.greenhouse.io/acme/jobs/1", "title": "Product Manager",
                             "updated_at": "2026-09-20T00:00:00Z", "content": "<p>Own the roadmap.</p>"}]}
        with mock.patch.object(hiddenjob, "fetch_json", return_value=payload):
            postings = hiddenjob.ats_board_postings("greenhouse", "acme", "Acme")
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0]["url"], "https://job-boards.greenhouse.io/acme/jobs/1")
        self.assertEqual(postings[0]["title"], "Product Manager")
        self.assertEqual(postings[0]["company"], "Acme")
        self.assertIn("Own the roadmap.", postings[0]["description"])

    def test_ats_ashby_normalizes_postings(self):
        payload = {"jobs": [{"id": "abc", "jobUrl": "https://jobs.ashbyhq.com/acme/abc", "title": "IT Support Engineer",
                             "publishedAt": "2026-09-19T00:00:00Z", "descriptionHtml": "<p>Help users.</p>"}]}
        with mock.patch.object(hiddenjob, "fetch_json", return_value=payload):
            postings = hiddenjob.ats_board_postings("ashby", "acme", "Acme")
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0]["url"], "https://jobs.ashbyhq.com/acme/abc")
        self.assertIn("Help users.", postings[0]["description"])

    def test_ats_lever_normalizes_postings(self):
        payload = [{"hostedUrl": "https://jobs.lever.co/acme/xyz", "text": "Forward Deployed Engineer",
                    "createdAt": 1758758400000, "description": "<p>Work with customers.</p>"}]
        with mock.patch.object(hiddenjob, "fetch_json", return_value=payload):
            postings = hiddenjob.ats_board_postings("lever", "acme", "Acme")
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0]["title"], "Forward Deployed Engineer")
        self.assertTrue(postings[0]["date_posted"].startswith("2025-09-25"))

    def test_ats_unsupported_kind_is_refused(self):
        with self.assertRaises(hiddenjob.FetchBlocked):
            hiddenjob.ats_board_postings("linkedin", "1337", "LinkedIn")

    def test_ats_timeout_passes_through_to_fetch(self):
        payload = {"jobs": []}
        with mock.patch.object(hiddenjob, "fetch_json", return_value=payload) as fetch:
            hiddenjob.ats_board_postings("greenhouse", "acme", "Acme", timeout=7)
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.kwargs.get("timeout"), 7)

    def test_host_sources_only_enables_explicit_hosts(self):
        cfg = {"company_hosts": [{"company": "On", "host": "careers.on.test", "enabled": True},
                                 {"company": "Off", "host": "careers.off.test", "enabled": False},
                                 {"company": "Default", "host": "careers.default.test"}]}
        sources = hiddenjob.host_sources(cfg)
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["name"], "host:careers.on.test")
        self.assertEqual(sources[0]["robots_url"], "https://careers.on.test/robots.txt")
        self.assertIn("job_url_regex", sources[0])

    def test_sync_pulls_ats_targets_and_skips_unsupported(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); (root / "config").mkdir()
            config = root / "config" / "targets.json"
            registry = root / "config" / "targets-local.json"
            registry.write_text(json.dumps({"targets": [
                {"company": "Acme", "ats": {"kind": "ashby", "board": "acme"}},
                {"company": "Stale", "ats": {"kind": "ashby", "board": "stale"}, "enabled": False},
                {"company": "Nope", "ats": {"kind": "linkedin", "board": "1337"}},
            ]}))
            config.write_text(json.dumps({"data_dir": "ledger", "sources": [], "ats_targets_file": "targets-local.json"}))
            postings = [{"url": "https://jobs.ashbyhq.com/acme/1", "title": "Engineer", "company": "Acme",
                         "date_posted": "", "description": "Build services", "evidence_text": "{}"}]
            args = argparse.Namespace(config=str(config), limit=10, max_sitemap_urls=10)
            def fake_boards(kind, board, company, timeout=15):
                if kind == "linkedin":
                    raise hiddenjob.FetchBlocked("unsupported ATS board kind: linkedin")
                return postings
            with mock.patch.object(hiddenjob, "ats_board_postings", side_effect=fake_boards):
                self.assertEqual(hiddenjob.cmd_sync(args), 0)
            rows = sqlite3.connect(root / "ledger" / "hiddenjob.sqlite3").execute("SELECT url, source FROM jobs").fetchall()
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row[0], "https://jobs.ashbyhq.com/acme/1")
            self.assertEqual(row[1], "ats:ashby:acme")
            con = sqlite3.connect(root / "ledger" / "hiddenjob.sqlite3")
            self.assertTrue(con.execute("SELECT evidence_path FROM jobs").fetchone()[0].endswith(".json"))


RANK_SPEC = importlib.util.spec_from_file_location("hiddenjob_rank", Path(__file__).parents[1] / "tools" / "hiddenjob_rank.py")
ranker = importlib.util.module_from_spec(RANK_SPEC)
RANK_SPEC.loader.exec_module(ranker)


class RankerGateTests(unittest.TestCase):
    """Regression gates for ranker false positives triaged 2026-09-26."""

    def tier(self, title, company="Acme", desc="", loc="", classification="unclassified"):
        return ranker.classify(title, company, desc, loc, classification)["tier"]

    def test_new_grad_pipeline_excluded(self):
        self.assertEqual(
            self.tier("Associate Product Manager, New Grad (2027 Start)", "Databricks"),
            "excluded")

    def test_intern_title_excluded(self):
        self.assertEqual(
            self.tier("Associate Product Manager Intern", "Coinbase"),
            "excluded")

    def test_europe_locked_role_excluded(self):
        self.assertEqual(
            self.tier("Solutions Engineer, Europe", "Linear"),
            "excluded")

    def test_perm_like_classification_surfaced_as_compliance_lead(self):
        # Compliance-channel notices are the discovery target: surfaced, never excluded.
        self.assertEqual(
            self.tier("Lead Product Manager (Multiple Positions) [REF LPM-B-102-CARC]",
                      "jobs.now", classification="perm-like"),
            "compliance-lead")

    def test_fresh_posting_gets_low_competition_boost(self):
        # Low-competition signal (2026-11-18): a posting from today scores
        # higher than the identical posting from 60 days ago, and is flagged.
        from datetime import date, timedelta
        today = date.today().isoformat()
        old = (date.today() - timedelta(days=60)).isoformat()
        fresh = ranker.classify("Support Engineer", "Acme", "", "", "unclassified", today)
        stale = ranker.classify("Support Engineer", "Acme", "", "", "unclassified", old)
        self.assertGreater(fresh["score"], stale["score"])
        self.assertIn("low-competition-fresh", fresh["reason"])
        self.assertNotIn("low-competition-fresh", stale["reason"])
        self.assertEqual(fresh["fresh_days"], 0)
        self.assertEqual(stale["fresh_days"], 60)

    def test_freshness_never_overrides_role_fit_gate(self):
        # A brand-new posting with no role family in the title must not
        # become actionable on freshness alone.
        from datetime import date
        c = ranker.classify("Underwater Basket Weaver", "Acme", "", "",
                            "unclassified", date.today().isoformat())
        self.assertNotEqual(c["tier"], "actionable")

    def test_unparseable_date_posted_is_neutral(self):
        c = ranker.classify("Support Engineer", "Acme", "", "", "unclassified", "not-a-date")
        self.assertIsNone(c["fresh_days"])
        self.assertNotIn("low-competition-fresh", c["reason"])

    def test_lca_and_recruitment_notice_also_surfaced(self):
        self.assertEqual(
            self.tier("Software Engineer", "jobs.now", classification="lca-like"),
            "compliance-lead")
        self.assertEqual(
            self.tier("Support Specialist", "jobs.now",
                      classification="recruitment-notice-like"),
            "compliance-lead")

    def test_notice_failing_fit_gate_stays_excluded(self):
        # The notice tier changes visibility, not fit: a Spanish-required or
        # out-of-band notice is still excluded for the person.
        self.assertEqual(
            self.tier("Customer Support Specialist - Spanish Required [REF 123]",
                      "jobs.now", classification="perm-like"),
            "excluded")
        self.assertEqual(
            self.tier("Senior Technical Program Manager [REF 456]",
                      "jobs.now", classification="perm-like"),
            "excluded")

    def test_senior_tpm_out_of_band(self):
        self.assertEqual(
            self.tier("Senior Technical Program Manager - Security", "OpenAI"),
            "excluded")

    def test_us_posting_mentioning_europe_in_description_not_excluded(self):
        self.assertNotEqual(
            self.tier("Product Support Specialist",
                      desc="Support our customers across the US and Europe.",
                      loc="San Francisco, CA"),
            "excluded")

    def test_qualified_posting_stays_actionable(self):
        self.assertEqual(
            self.tier("Product Support Specialist",
                      desc="Provide technical support for our SaaS platform via Zendesk.",
                      loc="Remote, United States"),
            "actionable")


class HackerNewsTests(unittest.TestCase):
    def test_company_parsed_from_hiring_title(self):
        with mock.patch.object(hiddenjob, "fetch_json") as fj:
            fj.side_effect = [
                [123, 456],
                {"type": "job", "id": 123, "title": "Stable (YC W20) Is Hiring Product Engineers",
                 "url": "https://example.com/careers", "time": 1790274558, "text": "Join us."},
                {"type": "job", "id": 456, "title": "Acme Hiring Designer",
                 "url": "", "time": 1790274558},
            ]
            records = hiddenjob.hackernews_jobs(limit=2)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["company"], "Stable")
        self.assertEqual(records[0]["source"], "hackernews")
        self.assertTrue(records[0]["url"].startswith("https://example.com"))
        self.assertEqual(records[1]["company"], "Acme")
        # Empty URL falls back to the HN item permalink.
        self.assertIn("news.ycombinator.com/item?id=456", records[1]["url"])

    def test_non_job_items_skipped(self):
        with mock.patch.object(hiddenjob, "fetch_json") as fj:
            fj.side_effect = [
                [123],
                {"type": "story", "id": 123, "title": "Not a job"},
            ]
            records = hiddenjob.hackernews_jobs(limit=1)
        self.assertEqual(records, [])

    def test_api_failure_returns_empty(self):
        with mock.patch.object(hiddenjob, "fetch_json", side_effect=hiddenjob.FetchBlocked("down")):
            self.assertEqual(hiddenjob.hackernews_jobs(limit=5), [])


class FeedSourceTests(unittest.TestCase):
    def test_remoteok_skips_legal_notice(self):
        payload = [
            {"legal": "API Terms of Service: link back to remoteok.com"},
            {"position": "Backend Engineer", "company": "Acme ",
             "url": "https://remoteok.com/remote-jobs/123",
             "date": "2026-09-26T16:00:26+00:00",
             "description": "<p>Build things.</p>"},
            {"slug": "not-a-job"},
        ]
        with mock.patch.object(hiddenjob, "fetch_json", return_value=payload) as fj:
            records = hiddenjob.remoteok_jobs(limit=10)
        fj.assert_called_once()
        self.assertIn("remoteok.com/api", fj.call_args[0][0])
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["title"], "Backend Engineer")
        self.assertEqual(records[0]["company"], "Acme")
        self.assertEqual(records[0]["source"], "remoteok")
        self.assertNotIn("<p>", records[0]["description"])

    def test_remoteok_failure_returns_empty(self):
        with mock.patch.object(hiddenjob, "fetch_json", side_effect=hiddenjob.FetchBlocked("down")):
            self.assertEqual(hiddenjob.remoteok_jobs(limit=5), [])

    def test_remotive_records(self):
        payload = {"jobs": [
            {"title": "Content Reviewer", "company_name": "TELUS Digital",
             "url": "https://remotive.com/remote-jobs/x-1",
             "publication_date": "2026-09-21T12:55:11",
             "description": "<p>Review content.</p>"},
            "not-a-dict",
        ]}
        with mock.patch.object(hiddenjob, "fetch_json", return_value=payload):
            records = hiddenjob.remotive_jobs(limit=10)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["company"], "TELUS Digital")
        self.assertEqual(records[0]["date_posted"], "2026-09-21T12:55:11")
        self.assertEqual(records[0]["source"], "remotive")

    def test_arbeitnow_epoch_date(self):
        payload = {"data": [
            {"title": "Designer", "company_name": "Studio X",
             "url": "https://www.arbeitnow.com/jobs/x-1",
             "location": "Berlin", "created_at": 1790553635,
             "description": "Design things."},
        ]}
        with mock.patch.object(hiddenjob, "fetch_json", return_value=payload):
            records = hiddenjob.arbeitnow_jobs(limit=10)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["company"], "Studio X")
        self.assertTrue(records[0]["date_posted"].startswith("2026-"))
        self.assertEqual(records[0]["source"], "arbeitnow")

    def test_usajobs_requires_key(self):
        self.assertEqual(hiddenjob.usajobs_jobs(limit=5, api_key=""), [])

    def test_usajobs_parses_search_result(self):
        body = json.dumps({"SearchResult": {"SearchResultItems": [
            {"MatchedObjectDescriptor": {
                "PositionTitle": "IT Specialist",
                "OrganizationName": "Department of Testing",
                "PositionURI": "https://www.usajobs.gov/job/123",
                "PublicationStartDate": "2026-09-20",
                "JobSummary": "Do IT things."}},
            {"MatchedObjectDescriptor": "not-a-dict"},
            "not-a-dict",
        ]}}).encode()
        resp = mock.MagicMock()
        resp.status = 200
        resp.read.return_value = body
        ctx = mock.MagicMock()
        ctx.__enter__.return_value = resp
        with mock.patch.object(hiddenjob.urllib.request, "urlopen", return_value=ctx) as uo:
            records = hiddenjob.usajobs_jobs(limit=10, api_key="k", keyword="IT")
        called_url = uo.call_args[0][0].full_url
        self.assertIn("data.usajobs.gov/api/search", called_url)
        self.assertIn("Keyword=IT", called_url)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["title"], "IT Specialist")
        self.assertEqual(records[0]["company"], "Department of Testing")
        self.assertEqual(records[0]["source"], "usajobs")

    def test_usajobs_uses_shim_without_key(self):
        body = json.dumps({"SearchResult": {"SearchResultItems": []}}).encode()
        resp = mock.MagicMock()
        resp.status = 200
        resp.read.return_value = body
        ctx = mock.MagicMock()
        ctx.__enter__.return_value = resp
        with mock.patch.dict(os.environ,
                             {"USAJOBS_SHIM_URL": "http://127.0.0.1:18711"}):
            with mock.patch.object(hiddenjob.urllib.request, "urlopen",
                                   return_value=ctx) as uo:
                records = hiddenjob.usajobs_jobs(limit=10)
        req = uo.call_args[0][0]
        self.assertTrue(
            req.full_url.startswith("http://127.0.0.1:18711/api/search"))
        self.assertIsNone(req.get_header("Authorization-Key"))
        self.assertEqual(records, [])

    def test_usajobs_site_parses_execute_search(self):
        body = json.dumps({
            "Total": "2",
            "Pager": {"HasNextPage": False, "CurrentPageIndex": 1},
            "Jobs": [{
                "DocumentID": 884340100,
                "Title": "Civil Engineer",
                "Agency": "U.S. Army Corps of Engineers",
                "Department": "Department of the Army",
                "LocationDisplay": "Okinawa, Japan",
                "SalaryDisplay": "Starting at $98,000 Per year",
                "PositionStartDate": "2026-09-15T00:00:00",
                "PositionEndDate": "2026-12-12T23:59:59.9970",
                "PositionID": "CEDD-26-13055626-DHA",
                "PositionURI": "https://www.usajobs.gov:443/job/884340100",
                "HiringPath": [{"SearchDisplay": "Open to the public"}],
                "WorkSchedule": "Full-time",
                "WorkType": "Permanent",
            }],
        }).encode()
        resp = mock.MagicMock()
        resp.status = 200
        resp.read.return_value = body
        ctx = mock.MagicMock()
        ctx.__enter__.return_value = resp
        with mock.patch.object(hiddenjob.urllib.request, "urlopen",
                               return_value=ctx) as uo:
            records = hiddenjob.usajobs_site_jobs(limit=10, keyword="engineer")
        req = uo.call_args[0][0]
        self.assertEqual(
            req.full_url, "https://www.usajobs.gov/Search/ExecuteSearch")
        self.assertEqual(req.get_method(), "POST")
        sent = json.loads(req.data.decode())
        self.assertEqual(sent["Keyword"], "engineer")
        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertEqual(rec["title"], "Civil Engineer")
        self.assertEqual(rec["company"], "U.S. Army Corps of Engineers")
        self.assertEqual(rec["url"], "https://www.usajobs.gov/job/884340100")
        self.assertEqual(rec["source"], "usajobs")
        self.assertIn("Okinawa, Japan", rec["description"])
        self.assertIn("$98,000", rec["description"])

    def test_usajobs_falls_back_to_site_on_api_401(self):
        site_body = json.dumps({
            "Total": "1",
            "Pager": {"HasNextPage": False},
            "Jobs": [{
                "DocumentID": 1,
                "Title": "Site Engineer",
                "Agency": "Test Agency",
                "PositionURI": "https://www.usajobs.gov/job/1",
            }],
        }).encode()
        site_resp = mock.MagicMock()
        site_resp.status = 200
        site_resp.read.return_value = site_body
        site_ctx = mock.MagicMock()
        site_ctx.__enter__.return_value = site_resp
        err = urllib.error.HTTPError(
            "http://127.0.0.1:18711/api/search", 401, "Unauthorized", {}, None)
        with mock.patch.dict(os.environ,
                             {"USAJOBS_SHIM_URL": "http://127.0.0.1:18711"}):
            with mock.patch.object(hiddenjob.urllib.request, "urlopen",
                                   side_effect=[err, site_ctx]) as uo:
                records = hiddenjob.usajobs_jobs(limit=10, keyword="engineer")
        self.assertEqual(uo.call_count, 2)
        site_req = uo.call_args[0][0]
        self.assertEqual(
            site_req.full_url, "https://www.usajobs.gov/Search/ExecuteSearch")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["title"], "Site Engineer")


class UsajobsHistoricTests(unittest.TestCase):
    def _ctx(self, body: bytes, status: int = 200):
        resp = mock.MagicMock()
        resp.status = status
        resp.read.return_value = body
        ctx = mock.MagicMock()
        ctx.__enter__.return_value = resp
        return ctx

    def test_historic_parses_records(self):
        body = json.dumps({"data": [{
            "usajobsControlNumber": 875973400,
            "positionTitle": "IT Specialist",
            "hiringAgencyName": "Test Agency",
            "hiringDepartmentName": "Department of Testing",
            "positionOpenDate": "2026-09-28",
            "positionCloseDate": "2026-10-12",
            "minimumSalary": 80000,
            "maximumSalary": 120000,
            "salaryType": "Per Year",
            "teleworkEligible": "Y",
            "securityClearance": "Secret",
            "whoMayApply": "U.S. Citizens",
            "announcementNumber": "TEST-001",
            "positionlocations": [{
                "positionLocationCity": "San Francisco",
                "positionLocationState": "California",
                "positionLocationCountry": "United States"}],
        }]}).encode()
        with mock.patch.object(hiddenjob.urllib.request, "urlopen",
                               return_value=self._ctx(body)) as uo:
            records = hiddenjob.usajobs_historic_jobs(limit=50, days_back=3)
        req = uo.call_args[0][0]
        self.assertIn("data.usajobs.gov/api/historicjoa", req.full_url)
        self.assertIn("StartPositionOpenDate=", req.full_url)
        self.assertIsNone(req.get_header("Authorization-Key"))
        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertEqual(rec["title"], "IT Specialist")
        self.assertEqual(rec["company"], "Test Agency")
        self.assertEqual(rec["url"], "https://www.usajobs.gov/job/875973400")
        self.assertEqual(rec["source"], "usajobs")
        self.assertIn("Telework: Y", rec["description"])
        self.assertIn("San Francisco, California", rec["description"])

    def test_historic_keyword_filter(self):
        body = json.dumps({"data": [
            {"usajobsControlNumber": 1, "positionTitle": "Nurse",
             "hiringAgencyName": "VA"},
            {"usajobsControlNumber": 2, "positionTitle": "IT Specialist",
             "hiringAgencyName": "Test Agency"},
        ]}).encode()
        with mock.patch.object(hiddenjob.urllib.request, "urlopen",
                               return_value=self._ctx(body)):
            records = hiddenjob.usajobs_historic_jobs(keyword="nurse")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["title"], "Nurse")

    def test_historic_empty_slice(self):
        with mock.patch.object(hiddenjob.urllib.request, "urlopen",
                               return_value=self._ctx(b"204 No Content")):
            self.assertEqual(hiddenjob.usajobs_historic_jobs(), [])
        with mock.patch.object(hiddenjob.urllib.request, "urlopen",
                               return_value=self._ctx(b'{"data": []}')):
            self.assertEqual(hiddenjob.usajobs_historic_jobs(), [])


class AtsAdapterTests(unittest.TestCase):
    def test_smartrecruiters_builds_public_url(self):
        payload = {"content": [{
            "name": "Lead Artist", "uuid": "abc-123",
            "company": {"identifier": "NBCUniversal3", "name": "NBCUniversal"},
            "location": {"fullLocation": "New York, NY"},
            "department": {"label": "Design"},
            "releasedDate": "2026-09-26T00:00:04.332Z",
            "refNumber": "REF1"}]}
        with mock.patch.object(hiddenjob, "fetch_json", return_value=payload):
            postings = hiddenjob.ats_board_postings("smartrecruiters", "NBCUniversal3", "NBCUniversal")
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0]["url"], "https://jobs.smartrecruiters.com/NBCUniversal3/abc-123")
        self.assertEqual(postings[0]["title"], "Lead Artist")
        self.assertIn("New York, NY", postings[0]["description"])

    def test_workable_widget_listing(self):
        payload = {"jobs": [{
            "title": "Marketing Manager", "url": "https://apply.workable.com/j/ABC123",
            "shortcode": "ABC123", "published_on": "2026-08-26",
            "department": "Growth",
            "locations": [{"city": "", "country": "Serbia"}]}]}
        with mock.patch.object(hiddenjob, "fetch_json", return_value=payload):
            postings = hiddenjob.ats_board_postings("workable", "jobrack", "JobRack")
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0]["url"], "https://apply.workable.com/j/ABC123")
        self.assertEqual(postings[0]["date_posted"], "2026-08-26")
        self.assertIn("Serbia", postings[0]["description"])

    def test_personio_xml_feed(self):
        xml = ('<workzag-jobs><position><id>42</id><subcompany>Acme AG</subcompany>'
               '<office>Hybrid - Berlin</office><department>Eng</department>'
               '<name>Backend Engineer</name>'
               '<jobDescriptions><jobDescription><name>About</name>'
               '<value><![CDATA[Build APIs.]]></value></jobDescription></jobDescriptions>'
               '<createdAt>2026-08-19T10:04:22+00:00</createdAt></position></workzag-jobs>')
        with mock.patch.object(hiddenjob, "fetch", return_value=(xml, "https://x.jobs.personio.com/xml")):
            postings = hiddenjob.ats_board_postings("personio", "x", "")
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0]["url"], "https://x.jobs.personio.com/job/42")
        self.assertEqual(postings[0]["company"], "Acme AG")
        self.assertIn("Build APIs.", postings[0]["description"])

    def test_personio_bad_xml_blocked(self):
        with mock.patch.object(hiddenjob, "fetch", return_value=("not xml", "u")):
            with self.assertRaises(hiddenjob.FetchBlocked):
                hiddenjob.ats_board_postings("personio", "x", "")

    def test_unsupported_kind_still_refused(self):
        with self.assertRaises(hiddenjob.FetchBlocked):
            hiddenjob.ats_board_postings("notarealats", "x", "")


class BlindRunGateTests(unittest.TestCase):
    """Regression tests for the Nov 2026 blindness incident: the sync ran
    for weeks with every source timing out and the frozen ledger was read
    downstream as 'no new postings'. A run that cannot see must say so."""

    def setUp(self):
        hiddenjob._direct_down = False

    def tearDown(self):
        hiddenjob._direct_down = False

    def test_sync_marks_run_blind_when_all_sources_fail(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); (root / "config").mkdir(); config = root / "config" / "targets.json"
            config.write_text(json.dumps({"data_dir": "ledger", "sources": [
                {"name": "dead", "urls": ["https://example.test/jobs/1", "https://example.test/jobs/2"]},
            ]}))
            args = argparse.Namespace(config=str(config), limit=10, max_sitemap_urls=10)
            with mock.patch.object(hiddenjob, "fetch", side_effect=hiddenjob.FetchBlocked("timed out")):
                self.assertEqual(hiddenjob.cmd_sync(args), 0)
            coverage = json.loads((root / "ledger" / "last-sync-coverage.json").read_text())
            self.assertTrue(coverage["blind"])
            self.assertEqual(coverage["measured"], 0)
            self.assertGreaterEqual(coverage["failed"], 1)

    def test_urlopen_resilient_falls_back_to_proxy_on_transport_failure(self):
        req = urllib.request.Request("https://boards-api.greenhouse.io/v1/boards/x/jobs")
        sentinel = object()
        fake_opener = mock.Mock()
        fake_opener.open.return_value = sentinel
        with mock.patch.object(hiddenjob.urllib.request, "urlopen", side_effect=urllib.error.URLError("timed out")), \
             mock.patch.object(hiddenjob, "_proxy_opener", fake_opener):
            self.assertIs(hiddenjob.urlopen_resilient(req, 5), sentinel)

    def test_urlopen_resilient_does_not_retry_http_errors(self):
        req = urllib.request.Request("https://example.test/jobs/1")
        fake_opener = mock.Mock()
        with mock.patch.object(hiddenjob.urllib.request, "urlopen",
                               side_effect=urllib.error.HTTPError(req.full_url, 404, "not found", None, None)), \
             mock.patch.object(hiddenjob, "_proxy_opener", fake_opener):
            with self.assertRaises(urllib.error.HTTPError):
                hiddenjob.urlopen_resilient(req, 5)
        fake_opener.open.assert_not_called()

    def test_circuit_breaker_sends_later_requests_proxy_first(self):
        """2026-11-30 regression: direct-first per request burned a full
        timeout per board during an egress outage, exhausting the ATS
        phase deadline (41 boards deferred, run blind). After the first
        observed transport failure, later external requests must skip
        the direct route entirely."""
        sentinel = object()
        fake_opener = mock.Mock()
        fake_opener.open.return_value = sentinel
        direct = mock.Mock(side_effect=urllib.error.URLError("timed out"))
        with mock.patch.object(hiddenjob.urllib.request, "urlopen", direct), \
             mock.patch.object(hiddenjob, "_proxy_opener", fake_opener):
            req1 = urllib.request.Request("https://boards-api.greenhouse.io/v1/boards/a/jobs")
            self.assertIs(hiddenjob.urlopen_resilient(req1, 5), sentinel)
            self.assertTrue(hiddenjob._direct_down)
            self.assertEqual(direct.call_count, 1)
            req2 = urllib.request.Request("https://boards-api.greenhouse.io/v1/boards/b/jobs")
            self.assertIs(hiddenjob.urlopen_resilient(req2, 5), sentinel)
            self.assertEqual(direct.call_count, 1)

    def test_init_scaffolds_ats_targets_file(self):
        """2026-11-30 public-clone check: init wrote targets.json (which
        enables the ATS phase) but not the hiddenjobs-targets.json registry
        it points at, so every fresh-clone sync warned and skipped ATS."""
        with tempfile.TemporaryDirectory() as temp:
            cfg = Path(temp) / "config" / "targets.json"
            args = argparse.Namespace(config=str(cfg), force=False)
            self.assertEqual(hiddenjob.cmd_init(args), 0)
            self.assertTrue(cfg.exists())
            self.assertTrue((Path(temp) / "config" / "hiddenjobs-targets.json").exists())

    def test_circuit_breaker_never_proxies_localhost(self):
        sentinel = object()
        fake_opener = mock.Mock()
        hiddenjob._direct_down = True
        with mock.patch.object(hiddenjob.urllib.request, "urlopen", return_value=sentinel) as direct, \
             mock.patch.object(hiddenjob, "_proxy_opener", fake_opener):
            req = urllib.request.Request("http://127.0.0.1:18711/api/jobs")
            self.assertIs(hiddenjob.urlopen_resilient(req, 5), sentinel)
            direct.assert_called_once()
        fake_opener.open.assert_not_called()


class MiniRouteTests(unittest.TestCase):
    """Regression tests for the third fetch route (2026-12-05): the direct
    and proxy legs both traverse this VM's single gateway, so the gateway
    stall that morning killed all 16 sources with both fallbacks in place
    (measured=0, blind). The Mac mini route leaves from a different
    network entirely and is the first fallback that can survive it."""

    def setUp(self):
        hiddenjob._direct_down = False
        hiddenjob._mini_engaged = False

    def tearDown(self):
        hiddenjob._direct_down = False
        hiddenjob._mini_engaged = False

    def _req(self, url="https://boards-api.greenhouse.io/v1/boards/x/jobs"):
        return urllib.request.Request(url)

    def _dead_vm_legs(self):
        """Patch direct + proxy to transport-fail; returns (direct, opener)."""
        direct = mock.Mock(side_effect=urllib.error.URLError("timed out"))
        opener = mock.Mock()
        opener.open.side_effect = urllib.error.URLError("timed out")
        return direct, opener

    def test_mini_route_serves_when_direct_and_proxy_transport_fail(self):
        sentinel = object()
        direct, opener = self._dead_vm_legs()
        with mock.patch.object(hiddenjob.urllib.request, "urlopen", direct), \
             mock.patch.object(hiddenjob, "_proxy_opener", opener), \
             mock.patch.object(hiddenjob, "_mini_fetch", return_value=sentinel) as mini:
            self.assertIs(hiddenjob.urlopen_resilient(self._req(), 5), sentinel)
        mini.assert_called_once()
        self.assertTrue(hiddenjob._mini_engaged)

    def test_http_error_from_direct_is_not_rerouted(self):
        req = self._req()
        opener = mock.Mock()
        with mock.patch.object(hiddenjob.urllib.request, "urlopen",
                               side_effect=urllib.error.HTTPError(
                                   req.full_url, 500, "server error", None, None)), \
             mock.patch.object(hiddenjob, "_proxy_opener", opener), \
             mock.patch.object(hiddenjob, "_mini_fetch") as mini:
            with self.assertRaises(urllib.error.HTTPError):
                hiddenjob.urlopen_resilient(req, 5)
        opener.open.assert_not_called()
        mini.assert_not_called()

    def test_http_error_from_proxy_is_not_rerouted(self):
        req = self._req()
        opener = mock.Mock()
        opener.open.side_effect = urllib.error.HTTPError(
            req.full_url, 403, "forbidden", None, None)
        with mock.patch.object(hiddenjob.urllib.request, "urlopen",
                               side_effect=urllib.error.URLError("timed out")), \
             mock.patch.object(hiddenjob, "_proxy_opener", opener), \
             mock.patch.object(hiddenjob, "_mini_fetch") as mini:
            with self.assertRaises(urllib.error.HTTPError) as caught:
                hiddenjob.urlopen_resilient(req, 5)
        self.assertEqual(caught.exception.code, 403)
        mini.assert_not_called()

    def test_http_error_from_mini_route_is_not_rerouted(self):
        req = self._req()
        direct, opener = self._dead_vm_legs()
        err = urllib.error.HTTPError(req.full_url, 404, "not found", None, None)
        with mock.patch.object(hiddenjob.urllib.request, "urlopen", direct), \
             mock.patch.object(hiddenjob, "_proxy_opener", opener), \
             mock.patch.object(hiddenjob, "_mini_fetch", side_effect=err):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                hiddenjob.urlopen_resilient(req, 5)
        self.assertEqual(caught.exception.code, 404)

    def test_breaker_sends_later_requests_mini_first(self):
        """Once a request has fallen through to the Mini route, the next
        request must not re-burn the two dead VM routes first."""
        sentinel1, sentinel2 = object(), object()
        direct, opener = self._dead_vm_legs()
        with mock.patch.object(hiddenjob.urllib.request, "urlopen", direct), \
             mock.patch.object(hiddenjob, "_proxy_opener", opener), \
             mock.patch.object(hiddenjob, "_mini_fetch",
                               side_effect=[sentinel1, sentinel2]) as mini:
            self.assertIs(hiddenjob.urlopen_resilient(self._req(), 5), sentinel1)
            self.assertEqual(direct.call_count, 1)
            self.assertEqual(opener.open.call_count, 1)
            self.assertIs(hiddenjob.urlopen_resilient(self._req(), 5), sentinel2)
            self.assertEqual(direct.call_count, 1)
            self.assertEqual(opener.open.call_count, 1)
            self.assertEqual(mini.call_count, 2)

    def test_mini_engaged_falls_back_to_vm_legs_when_mini_fails(self):
        hiddenjob._mini_engaged = True
        sentinel = object()
        with mock.patch.object(hiddenjob, "_mini_fetch",
                               side_effect=urllib.error.URLError("ssh down")), \
             mock.patch.object(hiddenjob.urllib.request, "urlopen",
                               return_value=sentinel):
            self.assertIs(hiddenjob.urlopen_resilient(self._req(), 5), sentinel)

    def test_localhost_is_never_mini_routed(self):
        hiddenjob._mini_engaged = True
        sentinel = object()
        with mock.patch.object(hiddenjob.urllib.request, "urlopen",
                               return_value=sentinel) as direct, \
             mock.patch.object(hiddenjob, "_mini_fetch") as mini:
            req = urllib.request.Request("http://127.0.0.1:18711/api/search?x=1")
            self.assertIs(hiddenjob.urlopen_resilient(req, 5), sentinel)
            direct.assert_called_once()
        mini.assert_not_called()

    def test_mini_route_disabled_via_env_restores_two_route_behavior(self):
        direct, opener = self._dead_vm_legs()
        with mock.patch.dict(os.environ, {"HIDDENJOB_MINI_ROUTE": "off"}), \
             mock.patch.object(hiddenjob.urllib.request, "urlopen", direct), \
             mock.patch.object(hiddenjob, "_proxy_opener", opener), \
             mock.patch.object(hiddenjob, "_mini_fetch") as mini:
            with self.assertRaises(urllib.error.URLError):
                hiddenjob.urlopen_resilient(self._req(), 5)
        mini.assert_not_called()
        self.assertFalse(hiddenjob._mini_engaged)

    def test_force_direct_down_skips_direct_attempt(self):
        sentinel = object()
        opener = mock.Mock()
        opener.open.return_value = sentinel
        direct = mock.Mock(side_effect=AssertionError("direct must be skipped"))
        with mock.patch.dict(os.environ, {"HIDDENJOB_FORCE_DIRECT_DOWN": "1"}), \
             mock.patch.object(hiddenjob.urllib.request, "urlopen", direct), \
             mock.patch.object(hiddenjob, "_proxy_opener", opener):
            self.assertIs(hiddenjob.urlopen_resilient(self._req(), 5), sentinel)
        direct.assert_not_called()
        self.assertTrue(hiddenjob._direct_down)

    def _fake_subprocess(self, run_result=None, run_side_effect=None):
        fake = mock.Mock()
        fake.TimeoutExpired = subprocess.TimeoutExpired
        if run_side_effect is not None:
            fake.run = mock.Mock(side_effect=run_side_effect)
        else:
            fake.run = mock.Mock(return_value=run_result)
        return fake

    def test_mini_fetch_builds_ssh_curl_and_parses_trailer(self):
        proc = mock.Mock(returncode=0, stderr=b"",
                         stdout=b'{"ok": true}\n__HIDDENJOB_MINI__ 200 https://example.test/final')
        fake = self._fake_subprocess(run_result=proc)
        req = urllib.request.Request("https://example.test/start",
                                     headers={"User-Agent": "Hiddenjob-Test"})
        with mock.patch.object(hiddenjob, "subprocess", fake):
            with hiddenjob._mini_fetch(req, 7) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.geturl(), "https://example.test/final")
                self.assertEqual(resp.read(), b'{"ok": true}')
        cmd = fake.run.call_args[0][0]
        self.assertEqual(cmd[0], "ssh")
        self.assertEqual(cmd[1:3], ["-F", hiddenjob.MINI_SSH_CONFIG])
        remote = cmd[-1]
        self.assertIn("curl", remote)
        self.assertIn("--max-time", remote)
        self.assertIn("https://example.test/start", remote)
        self.assertIn("User-agent: Hiddenjob-Test", remote)
        self.assertEqual(fake.run.call_args[1]["timeout"], 22)

    def test_mini_fetch_http_error_carries_status_and_body(self):
        proc = mock.Mock(returncode=0, stderr=b"",
                         stdout=b"missing\n__HIDDENJOB_MINI__ 404 https://example.test/x")
        fake = self._fake_subprocess(run_result=proc)
        with mock.patch.object(hiddenjob, "subprocess", fake):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                hiddenjob._mini_fetch(self._req("https://example.test/x"), 5)
        self.assertEqual(caught.exception.code, 404)
        self.assertEqual(caught.exception.read(), b"missing")

    def test_mini_fetch_transport_failures_raise_urlerror(self):
        proc = mock.Mock(returncode=255, stderr=b"ssh: connect failed", stdout=b"")
        fake = self._fake_subprocess(run_result=proc)
        with mock.patch.object(hiddenjob, "subprocess", fake):
            with self.assertRaises(urllib.error.URLError) as caught:
                hiddenjob._mini_fetch(self._req("https://example.test/x"), 5)
        self.assertNotIsInstance(caught.exception, urllib.error.HTTPError)
        fake_timeout = self._fake_subprocess(
            run_side_effect=subprocess.TimeoutExpired(cmd=["ssh"], timeout=20))
        with mock.patch.object(hiddenjob, "subprocess", fake_timeout):
            with self.assertRaises(urllib.error.URLError):
                hiddenjob._mini_fetch(self._req("https://example.test/x"), 5)


class StageKeepsProgressTests(unittest.TestCase):
    """Re-staging a URL must not roll an application back. Temporary ledgers only."""

    URL = "https://example.test/jobs/1"

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        root = Path(self._temp.name); (root / "config").mkdir()
        self.config = root / "config" / "targets.json"
        self.config.write_text(json.dumps({"data_dir": "ledger", "sources": []}))
        con, _ = hiddenjob.with_db(self._args())
        con.execute("INSERT INTO jobs(url,source,last_checked) VALUES(?,?,?)", (self.URL, "test", "2026-01-01T00:00:00+00:00"))
        con.commit(); con.close()

    def _args(self, **extra):
        return argparse.Namespace(config=str(self.config), url=self.URL, **extra)

    def _stage(self, note=None):
        return hiddenjob.cmd_stage(self._args(note=note))

    def _track(self, state, note=None):
        return hiddenjob.cmd_track(self._args(state=state, note=note))

    def _row(self):
        con, _ = hiddenjob.with_db(self._args())
        try:
            row = con.execute("SELECT state,note,updated_at FROM applications WHERE job_url=?", (self.URL,)).fetchone()
            return None if row is None else dict(row)
        finally:
            con.close()

    def _set_updated_at(self, value):
        con, _ = hiddenjob.with_db(self._args())
        con.execute("UPDATE applications SET updated_at=? WHERE job_url=?", (value, self.URL)); con.commit(); con.close()

    def test_staging_new_url_creates_staged_record(self):
        self.assertEqual(self._stage(note="looks good"), 0)
        row = self._row()
        self.assertEqual(row["state"], "staged"); self.assertEqual(row["note"], "looks good")
        self.assertTrue(row["updated_at"])

    def test_staging_new_url_without_note_stores_empty_note(self):
        self.assertEqual(self._stage(), 0)
        self.assertEqual(self._row()["note"], "")

    def test_staging_unknown_url_still_refused(self):
        with self.assertRaises(SystemExit):
            hiddenjob.cmd_stage(argparse.Namespace(config=str(self.config), url="https://example.test/jobs/unknown", note=None))

    def test_restaging_submitted_keeps_record_and_exits_nonzero(self):
        self._stage(note="first look"); self._track("submitted", note="confirmation 123")
        self._set_updated_at("2026-02-02T00:00:00+00:00")
        before = self._row()
        with self.assertRaises(SystemExit) as caught:
            self._stage(note="should not land")
        self.assertIn("submitted", str(caught.exception.code))
        self.assertEqual(self._row(), before)

    def test_restaging_any_progressed_state_is_refused(self):
        for state in ["submitted", "interview", "offer", "rejected", "withdrawn", "closed", "prefilled"]:
            with self.subTest(state=state):
                self._stage()
                con, _ = hiddenjob.with_db(self._args())
                con.execute("UPDATE applications SET state=?,note=?,updated_at=? WHERE job_url=?", (state, "kept", "2026-03-03T00:00:00+00:00", self.URL))
                con.commit(); con.close()
                before = self._row()
                with self.assertRaises(SystemExit) as caught:
                    self._stage()
                self.assertIn(state, str(caught.exception.code))
                self.assertEqual(self._row(), before)
                con, _ = hiddenjob.with_db(self._args())
                con.execute("DELETE FROM applications WHERE job_url=?", (self.URL,)); con.commit(); con.close()

    def test_apply_still_refuses_after_restage_attempt_on_submitted(self):
        self._stage(); self._track("submitted")
        with self.assertRaises(SystemExit):
            self._stage()
        apply_args = self._args(profile="/nonexistent/profile.json", submit=False, confirm_submit=False, dry_run=True)
        with mock.patch.object(hiddenjob.subprocess, "run") as run:
            with self.assertRaises(SystemExit) as caught:
                hiddenjob.cmd_apply(apply_args)
        run.assert_not_called()
        self.assertIn("refusing to apply twice", str(caught.exception.code))

    def test_restaging_staged_or_drafted_keeps_state_and_note_without_new_note(self):
        for state in ["staged", "drafted"]:
            with self.subTest(state=state):
                self._stage(note="original")
                if state == "drafted":
                    self._track("drafted", note="original")
                self._set_updated_at("2026-04-04T00:00:00+00:00")
                before = self._row()
                self.assertEqual(self._stage(), 0)
                self.assertEqual(self._row(), before)
                con, _ = hiddenjob.with_db(self._args())
                con.execute("DELETE FROM applications WHERE job_url=?", (self.URL,)); con.commit(); con.close()

    def test_restaging_staged_or_drafted_replaces_note_when_given(self):
        for state in ["staged", "drafted"]:
            with self.subTest(state=state):
                self._stage(note="original")
                if state == "drafted":
                    self._track("drafted", note="original")
                self.assertEqual(self._stage(note="updated"), 0)
                row = self._row()
                self.assertEqual(row["state"], state); self.assertEqual(row["note"], "updated")
                con, _ = hiddenjob.with_db(self._args())
                con.execute("DELETE FROM applications WHERE job_url=?", (self.URL,)); con.commit(); con.close()

    def test_cli_restage_of_submitted_exits_nonzero_naming_state(self):
        self._stage(); self._track("submitted", note="kept")
        result = subprocess.run(["python3", str(Path(__file__).parents[1] / "hiddenjob.py"), "--config", str(self.config), "stage", self.URL],
                                text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("submitted", result.stderr)
        row = self._row(); self.assertEqual(row["state"], "submitted"); self.assertEqual(row["note"], "kept")
