import datetime as dt
import unittest
from research import wayback

ROOT = "https://docs.example.org/help/"
HOME = ROOT + "start.htm"
OTHER = ROOT + "next.htm"
NOW = dt.datetime(2026, 12, 16, 20, 0, 0, tzinfo=dt.timezone.utc)


def capture(stamp, url=HOME):
  return f"Results:\n  URL: https://web.archive.org/web/{stamp}/{url}\n  Status: 200\n"


class PlanTests(unittest.TestCase):
  def test_discovery_deduplicates_and_does_not_follow_other_scopes(self):
    visited = []
    def read(url):
      visited.append(url)
      return ('<a href="next.htm#top">Next</a><a href="next.htm">Duplicate</a>'
              '<a href="../help2/other.htm">Sibling</a><a href="https://else.example.org/">Offsite</a>'
              '<a href="next.htm?secret=123">Query</a>')
    plan = wayback.discover(HOME, ROOT, read=read)
    self.assertEqual(visited, [HOME, OTHER])
    self.assertEqual(plan["urls"], [HOME, OTHER])
    self.assertFalse(plan["truncated"])

  def test_limit_and_errors_are_not_reported_as_complete(self):
    plan = wayback.discover(HOME, ROOT, limit=1, read=lambda _: '<a href="next.htm">Next</a>')
    self.assertTrue(plan["truncated"])
    def blocked(_):
      raise OSError("unavailable")
    self.assertEqual(wayback.discover(HOME, ROOT, read=blocked)["discoveryErrors"], {HOME: "unavailable"})

  def test_secret_queries_traversal_and_ip_sources_are_rejected(self):
    for url in (HOME + "?token=secret", ROOT + "%2e%2e/test", ROOT + "../admin",
                "https://127.0.0.1/a", "http://docs.example.org/help/a"):
      with self.assertRaises(ValueError):
        wayback.normalize(url)


class CaptureTests(unittest.IsolatedAsyncioTestCase):
  async def test_submitted_is_not_verified_until_exact_fresh_capture_appears(self):
    calls, delays = [], []
    outcomes = ["Submitted\nJob ID: wp-14", capture("20261216195959"),
                capture("20261216200002", OTHER), capture("20261216200004")]
    async def call(tool, params):
      calls.append((tool, params))
      return outcomes.pop(0)
    async def sleep(seconds):
      delays.append(seconds)
    (row,) = await wayback.process([HOME], call, sleep=sleep, now=lambda: NOW)
    self.assertEqual(row["status"], "newly_archived")
    self.assertEqual(row["jobId"], "wp-14")
    self.assertEqual(row["timestamp"], "20261216200004")
    self.assertEqual(delays, [5, 10, 20])
    self.assertEqual([tool for tool, _ in calls].count("save_url"), 1)
    self.assertFalse(calls[0][1]["captureOutlinks"])

  async def test_existing_snapshot_can_skip_spn(self):
    async def call(tool, params):
      self.assertEqual(tool, "search_archives")
      return capture("20260101000000")
    (row,) = await wayback.process([HOME], call, reuse=True)
    self.assertEqual(row["status"], "already_archived")

  async def test_accepted_without_proof_and_failure_are_distinct(self):
    async def call(tool, params):
      self.assertEqual(tool, "save_url")
      if params["url"] == OTHER:
        raise ValueError("rate limited")
      return "Job ID: wp-14"
    result = await wayback.process([HOME, OTHER], call, attempts=0)
    self.assertEqual([row["status"] for row in result], ["unverified", "failed"])
    self.assertEqual(result[1]["reason"], "rate limited")


if __name__ == "__main__":
  unittest.main()
