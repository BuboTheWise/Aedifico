#!/usr/bin/env python3
"""Test for check_pr_comment_status.py — third-party PR reply delinquency.

Covers the pure logic: timestamp parsing, author extraction, verdict rule,
and the delinquency classification in scan_pr (with gh_api monkeypatched).

Run: python3 test_check_pr_comment_status.py
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_pr_comment_status as m


def ts(days_ago: float) -> str:
    """ISO timestamp N days before now (UTC), Z-suffixed like the GitHub API."""
    dt = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


NOW = datetime.now(timezone.utc)


class TestParseTs(unittest.TestCase):
    def test_z_suffix(self):
        self.assertIsNotNone(m.parse_ts("2026-12-21T10:00:00Z"))

    def test_offset(self):
        self.assertIsNotNone(m.parse_ts("2026-12-21T10:00:00+00:00"))

    def test_invalid(self):
        self.assertIsNone(m.parse_ts("not-a-date"))

    def test_empty(self):
        self.assertIsNone(m.parse_ts(""))

    def test_none(self):
        self.assertIsNone(m.parse_ts(None))


class TestLoginOf(unittest.TestCase):
    def test_nested_user(self):
        """Test login extraction from nested GitHub API response."""
        self.assertEqual(m.login_of({"user": {"login": "TestUser"}}), "testuser")

    def test_missing_user(self):
        """Test login extraction when user object is absent."""
        self.assertEqual(m.login_of({"body": "x"}), "")

    def test_non_dict(self):
        """Test login extraction from non-dict input."""
        self.assertEqual(m.login_of(None), "")

    def test_lowercased(self):
        """Test login extraction handles mixed case in GitHub API response."""
        self.assertEqual(m.login_of({"user": {"login": "MiXeD"}}), "mixed")


class TestClassifyVerdict(unittest.TestCase):
    def test_green(self):
        status, stale = m.classify_verdict([], 0, 168.0)
        self.assertEqual(status, "green")
        self.assertEqual(stale, 0)

    def test_yellow_one_delinquent(self):
        rows = [{"pending_age_hours": 10}]
        status, _ = m.classify_verdict(rows, 0, 168.0)
        self.assertEqual(status, "yellow")

    def test_yellow_two_delinquent(self):
        rows = [{"pending_age_hours": 10}, {"pending_age_hours": 20}]
        status, _ = m.classify_verdict(rows, 0, 168.0)
        self.assertEqual(status, "yellow")

    def test_red_three_delinquent(self):
        rows = [{"pending_age_hours": 10}] * 3
        status, _ = m.classify_verdict(rows, 0, 168.0)
        self.assertEqual(status, "red")

    def test_red_stale_age(self):
        # Only one delinquent PR, but its pending comment is older than red age.
        rows = [{"pending_age_hours": 200}]
        status, stale = m.classify_verdict(rows, 0, 168.0)
        self.assertEqual(status, "red")
        self.assertEqual(stale, 1)

    def test_yellow_on_api_errors(self):
        status, _ = m.classify_verdict([], 1, 168.0)
        self.assertEqual(status, "yellow")


class TestScanPr(unittest.TestCase):
    """scan_pr is network-bound via gh_api; monkeypatch it with canned data."""

    def setUp(self):
        """Set up test fixtures."""
        self.skip = {"testuser"}  # Generic test skip; overridden by env/config in integration tests
        self.pr = {"number": 42, "title": "test PR", "created_at": ts(30),
                   "html_url": "https://github.com/x/y/pull/42"}

    def _fake_gh(self, issue_comments=None, review_comments=None, reviews=None):
        def fake(path, timeout=30):
            base = path.split("?")[0]
            if base.endswith("/issues/42/comments"):
                return issue_comments or [], None
            if base.endswith("/pulls/42/comments"):
                return review_comments or [], None
            if base.endswith("/pulls/42/reviews"):
                return reviews or [], None
            return [], None
        return fake

    def test_no_comments_not_delinquent(self):
        with patch.object(m, "gh_api", self._fake_gh()):
            row = m.scan_pr("x/y", self.pr, self.skip, NOW)
        self.assertFalse(row["delinquent"])
        self.assertEqual(row["total_comments"], 0)

    def test_third_party_newer_is_delinquent(self):
        # Third-party comment 1 day ago; our reply 5 days ago -> delinquent.
        issue = [{"created_at": ts(1), "user": {"login": "reviewer"}}]
        ours = [{"created_at": ts(5), "user": {"login": "testuser"}}]
        combined = issue + ours  # gh returns them; order irrelevant (max used)
        with patch.object(m, "gh_api", self._fake_gh(issue_comments=combined)):
            row = m.scan_pr("x/y", self.pr, self.skip, NOW)
        self.assertTrue(row["delinquent"])
        self.assertIsNotNone(row["pending_age_hours"])

    def test_our_reply_newer_not_delinquent(self):
        issue = [{"created_at": ts(5), "user": {"login": "reviewer"}},
                 {"created_at": ts(1), "user": {"login": "testuser"}}]
        with patch.object(m, "gh_api", self._fake_gh(issue_comments=issue)):
            row = m.scan_pr("x/y", self.pr, self.skip, NOW)
        self.assertFalse(row["delinquent"])

    def test_changes_requested_review_counts(self):
        reviews = [{"body": "please fix", "state": "CHANGES_REQUESTED",
                    "submitted_at": ts(2), "user": {"login": "reviewer"}}]
        with patch.object(m, "gh_api", self._fake_gh(reviews=reviews)):
            row = m.scan_pr("x/y", self.pr, self.skip, NOW)
        self.assertTrue(row["delinquent"])
        self.assertEqual(row["total_comments"], 1)

    def test_empty_review_body_ignored(self):
        reviews = [{"body": "", "state": "COMMENTED",
                    "submitted_at": ts(2), "user": {"login": "reviewer"}}]
        with patch.object(m, "gh_api", self._fake_gh(reviews=reviews)):
            row = m.scan_pr("x/y", self.pr, self.skip, NOW)
        self.assertEqual(row["total_comments"], 0)
        self.assertFalse(row["delinquent"])


class TestDiscoverOwnLogins(unittest.TestCase):
    """_discover_own_logins(): env parsing per spec §2/§4 (rework finding d)."""

    def test_comma_separated_env(self):
        with patch.dict(os.environ, {"AEDIFICO_OWN_LOGINS": "qauser1,qauser2"}):
            result = m._discover_own_logins()
        self.assertEqual(result, {"qauser1", "qauser2"})

    def test_comma_with_whitespace_and_empties(self):
        with patch.dict(os.environ, {"AEDIFICO_OWN_LOGINS": " qauser1 ,, qauser2 "}):
            result = m._discover_own_logins()
        self.assertEqual(result, {"qauser1", "qauser2"})

    def test_single_login_env(self):
        with patch.dict(os.environ, {"AEDIFICO_OWN_LOGINS": "qauser1"}):
            result = m._discover_own_logins()
        self.assertEqual(result, {"qauser1"})

    def test_empty_env_degrades_to_set(self):
        # Empty/absent env → git config fallback → neutral empty (no crash)
        with patch.dict(os.environ, {"AEDIFICO_OWN_LOGINS": ""}):
            result = m._discover_own_logins()
        self.assertIsInstance(result, set)


if __name__ == "__main__":
    unittest.main(verbosity=2)