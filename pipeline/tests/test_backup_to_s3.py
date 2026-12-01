"""backup_to_s3.sh against a stub aws and scratch databases (2026-12-01).

A weekly upload timed out on 11-20 and the only trace was a line nothing
looked for; on 11-06 the crawl record never reached the bucket and the run
printed "done". The script now confirms every upload against the bucket and
ends on a line the morning check reads."""
import datetime
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "backup_to_s3.sh")
sys.path.insert(0, os.path.join(HERE, ".."))
import morning_check as mc

STUB = r'''#!/usr/bin/env python3
import os, re, shutil, sys
a = sys.argv[1:]
store, state = os.environ["STUB_STORE"], os.environ["STUB_STATE"]
fail, lose = os.environ.get("STUB_FAIL", ""), os.environ.get("STUB_LOSE", "")
times = int(os.environ.get("STUB_FAIL_TIMES", "99"))
if a[:2] == ["sts", "get-caller-identity"]:
    print("522029196375"); sys.exit(0)
if a[:2] == ["s3", "cp"]:
    src, dest = a[2], a[3]
    name = os.path.basename(src)
    key = dest.replace("s3://cardstock-backups/", "") + name
    if fail and re.search(fail, name):
        n_path = os.path.join(state, name + ".tries")
        n = int(open(n_path).read()) if os.path.exists(n_path) else 0
        open(n_path, "w").write(str(n + 1))
        if n < times:
            sys.stderr.write("upload failed: %s An error occurred (RequestTimeout)\n" % name); sys.exit(1)
    if not os.path.exists(src):
        sys.stderr.write("The user-provided path %s does not exist.\n" % src); sys.exit(255)
    if not (lose and re.search(lose, name)):
        os.makedirs(os.path.dirname(os.path.join(store, key)), exist_ok=True)
        shutil.copy(src, os.path.join(store, key))
    sys.exit(0)
if a[:2] == ["s3", "sync"]:
    sys.exit(0)
if a[:2] == ["s3api", "head-object"]:
    path = os.path.join(store, a[a.index("--key") + 1])
    if not os.path.exists(path):
        sys.exit(255)
    print(os.path.getsize(path)); sys.exit(0)
if a[:2] == ["s3api", "list-objects-v2"]:
    print(os.environ.get("STUB_NEWEST", "None")); sys.exit(0)
sys.exit(2)
'''

TODAY = datetime.datetime.now(datetime.timezone.utc).date()
FRIDAY = TODAY.isoweekday() == 5
WEEKLY = ("pc_crawl-", "pc_sales-", "x_cards-")


class Backup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.store, self.state = os.path.join(t, "bucket"), os.path.join(t, "state")
        data = os.path.join(t, "data")
        for d in (self.store, self.state, os.path.join(data, "ml_data"), os.path.join(data, "tcg_exports", "archive")):
            os.makedirs(d)
        with open(os.path.join(data, "ml_data", "a.csv"), "w") as f:
            f.write("a,b\n1,2\n")
        cards = sqlite3.connect(os.path.join(data, "x_cards.db"))
        cards.execute("CREATE TABLE cards (id)")
        cards.commit(); cards.close()
        pc = sqlite3.connect(os.path.join(t, "pc.db"))
        for tb in ("graded_price_history", "tcg_nm_history", "pricecharting", "tcg_sku_map", "tcg_csv_base",
                   "tcg_csv_imports", "tcg_sales_history", "tcg_sales_scan"):
            pc.execute(f"CREATE TABLE {tb} (a, b)")
            pc.execute(f"INSERT INTO {tb} VALUES (1, 2)")
        pc.commit(); pc.close()
        pred = sqlite3.connect(os.path.join(t, "pred.db"))
        pred.execute("CREATE TABLE reports (slug, body_html)"); pred.execute("CREATE TABLE articles (slug, body_html)")
        pred.execute("INSERT INTO articles VALUES ('a', '<p>x</p>')"); pred.commit(); pred.close()
        aws = os.path.join(t, "aws")
        with open(aws, "w") as f:
            f.write(STUB)
        os.chmod(aws, os.stat(aws).st_mode | stat.S_IEXEC)
        self.env = dict(os.environ, TCG_BACKUP_AWS=aws, TCG_BACKUP_DATA=data, TCG_BACKUP_PC_DB=os.path.join(t, "pc.db"),
                        TCG_BACKUP_PRED_DB=os.path.join(t, "pred.db"), TCG_BACKUP_RETRY_WAIT="0",
                        STUB_STORE=self.store, STUB_STATE=self.state,
                        STUB_NEWEST=f"pipeline/weekly/pc_crawl-{TODAY - datetime.timedelta(days=3)}.db.gz")

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, *args, **env):
        r = subprocess.run(["/bin/zsh", SCRIPT, *args], env=dict(self.env, **env), capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def uploaded(self, prefix):
        d = os.path.join(self.store, "pipeline", prefix)
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def flagged(self, log):
        """What the morning check would say about this log."""
        return [meaning for rx, meaning in mc.FAULTS for line in log.splitlines() if rx.search(line)]

    def test_a_plain_night(self):
        rc, log = self.run_script()
        self.assertEqual(rc, 0, log)
        self.assertEqual(self.uploaded("nightly"), [f"ml_csvs-{TODAY}.tar.gz", f"written-{TODAY}.db.gz"])
        if not FRIDAY:
            self.assertEqual(self.uploaded("weekly"), [])
        self.assertNotIn("NOT in S3", log)
        self.assertEqual(self.flagged(log), [])

    def test_weekly_carries_the_sales_counts(self):
        rc, log = self.run_script("--weekly")
        self.assertEqual(rc, 0, log)
        self.assertEqual(self.uploaded("weekly"),
                         [f"pc_crawl-{TODAY}.db.gz", f"pc_sales-{TODAY}.db.gz", f"x_cards-{TODAY}.db.gz"])

    def test_a_missed_week_is_made_up_on_any_night(self):
        old = TODAY - datetime.timedelta(days=11)
        rc, log = self.run_script(STUB_NEWEST=f"pipeline/weekly/pc_crawl-{old}.db.gz")
        self.assertEqual(rc, 0, log)
        self.assertIn(f"weekly set overdue: the newest crawl record in S3 is {old} (11 days)", log)
        self.assertEqual(len(self.uploaded("weekly")), 3)

    def test_one_timeout_is_retried(self):
        rc, log = self.run_script("--weekly", STUB_FAIL="pc_crawl", STUB_FAIL_TIMES="1")
        self.assertEqual(rc, 0, log)
        self.assertIn("did not upload (try 1 of 3)", log)
        self.assertIn(f"pc_crawl-{TODAY}.db.gz", self.uploaded("weekly"))
        self.assertEqual(self.flagged(log), [])        # it landed: nothing for the morning

    def test_a_failed_upload_is_named_and_the_rest_still_goes(self):
        rc, log = self.run_script("--weekly", STUB_FAIL="pc_crawl")
        self.assertEqual(rc, 1, log)
        self.assertIn(f"backup_to_s3: NOT in S3 tonight: pc_crawl-{TODAY}.db.gz", log)
        self.assertEqual(self.uploaded("weekly"), [f"pc_sales-{TODAY}.db.gz", f"x_cards-{TODAY}.db.gz"])
        self.assertIn("A backup did not reach S3", self.flagged(log))

    def test_an_upload_that_reports_success_but_is_not_there(self):
        # 11-06: the run printed "done" and the bucket has no crawl record for that day
        rc, log = self.run_script("--weekly", STUB_LOSE="pc_sales")
        self.assertEqual(rc, 1, log)
        self.assertIn(f"pc_sales-{TODAY}.db.gz is absent in the bucket", log)
        self.assertIn(f"NOT in S3 tonight: pc_sales-{TODAY}.db.gz", log)

    def test_no_connection_stops_before_the_big_dumps(self):
        rc, log = self.run_script("--weekly", STUB_FAIL="ml_csvs")
        self.assertEqual(rc, 1, log)
        self.assertIn("NOT in S3 tonight: anything", log)
        self.assertNotIn("--- weekly", log)

    def test_the_nightly_wrapper_line_is_flagged_too(self):
        self.assertIn("A backup did not reach S3", self.flagged("(backup_to_s3 failed — non-fatal)"))


if __name__ == "__main__":
    unittest.main()
