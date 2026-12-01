#!/bin/zsh
# S3 backups of the irreplaceable pipeline data (backlog item, done 2026-08-06).
# The three-way Mac/prod/trainer replication is NOT a backup — all copies sync
# within a day, so corruption or a bad pipeline write propagates everywhere
# before anyone notices. This puts point-in-time snapshots out of reach:
#
#   nightly            curated ml_data CSVs (price corrections, match overrides,
#                      tcg_nm_only — hand-maintained, tiny, priceless) and the
#                      written reports and articles (the reports and articles
#                      tables: the prose cannot be generated a second time)
#   Friday UTC/--weekly graded_price_history + tcg_nm_history + match table
#                      (the post-subscription-unrecoverable crawl record), the
#                      weekly sales counts (tcg_sales_history: TCGplayer serves
#                      about a year back, so older weeks exist only here) and
#                      the card catalogs
#
# Retention is by bucket lifecycle (pipeline/nightly/ 30d, pipeline/weekly/ 90d),
# so this script only ever uploads dated objects. store.db and the forecast
# archive are backed up FROM PROD (cardstock-backup-store.sh cron) — they live
# there, not here. Called at the end of the nightly refresh, best-effort (a
# backup failure never fails the refresh).
#
# 2026-12-01: a backup that did not reach S3 now says so. The 11-20 weekly
# upload timed out and the night's log carried one line nothing looked for;
# the 11-06 crawl record is not in the bucket although that run printed
# "done". Every upload is now confirmed against the bucket (same size) and
# tried up to three times, one failed part no longer skips the parts after
# it, and the run ends on a line morning_check.py reads:
#   backup_to_s3: NOT in S3 tonight: <files>
# A weekly set that is missing (the newest crawl record in the bucket is over
# a week old) is made on the next night, whatever the weekday.
set -u
# The TCG_BACKUP_* overrides exist for tests/test_backup_to_s3.py (a stub aws
# and scratch databases); the nightly sets none of them.
AWS=${TCG_BACKUP_AWS:-/usr/local/bin/aws}
# Pin to the cardstock account (see run_daily_refresh.sh): never let a leaked
# AWS_PROFILE aim these uploads at the client (870397520032) account.
export AWS_PROFILE=default
ACCT=$($AWS sts get-caller-identity --query Account --output text 2>/dev/null)
[ "$ACCT" = "522029196375" ] || { echo "ABORT: wrong AWS account '${ACCT:-none}'"; exit 1 }
BUCKET=cardstock-backups
DEST=s3://$BUCKET/pipeline
D=$(date -u +%F)   # UTC day basis (2026-08-14) — matches batch labels + log names
ONEPIECE=${TCG_BACKUP_DATA:-/Users/nicholasgonzalez/Developer/Projects/parent/one-piece}
CARDS=/Users/nicholasgonzalez/Developer/Projects/parent/tcg-predictor/dotnet/API/Data/cards
PC_DB=${TCG_BACKUP_PC_DB:-$CARDS/pricecharting.db}
PRED_DB=${TCG_BACKUP_PRED_DB:-$CARDS/predictions.db}
RETRY_WAIT=${TCG_BACKUP_RETRY_WAIT:-20}
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
MISSING=()

# put <local file> <prefix under pipeline/>: upload, then confirm the bucket
# holds an object of the same size. Three tries, RETRY_WAIT s apart (the 11-20
# failure was one RequestTimeout on a part). A file that never lands is
# named in MISSING and the script goes on to the next part.
put() {
  local f=$1 prefix=$2 name want got try
  name=$(basename "$f")
  want=$(stat -f %z "$f" 2>/dev/null)
  if [ -z "$want" ]; then
    echo "backup_to_s3: $name was not made"
    MISSING+=("$name")
    return 1
  fi
  for try in 1 2 3; do
    if $AWS s3 cp "$f" "$DEST/$prefix/" --only-show-errors; then
      got=$($AWS s3api head-object --bucket $BUCKET --key "pipeline/$prefix/$name" \
            --query ContentLength --output text 2>/dev/null)
      [ "$got" = "$want" ] && return 0
      echo "backup_to_s3: $name is ${got:-absent} in the bucket, $want here (try $try of 3)"
    else
      echo "backup_to_s3: $name did not upload (try $try of 3)"
    fi
    [ $try -lt 3 ] && /bin/sleep $RETRY_WAIT
  done
  MISSING+=("$name")
  return 1
}

echo "=== backup_to_s3 $D $(date '+%T') ==="
tar -czf "$TMP/ml_csvs-$D.tar.gz" -C "$ONEPIECE/ml_data" \
  $(cd "$ONEPIECE/ml_data" && ls *.csv 2>/dev/null | tr '\n' ' ')
# The first upload doubles as the test of the connection: with no way to
# reach S3 there is no point in dumping gigabytes for the uploads after it.
put "$TMP/ml_csvs-$D.tar.gz" nightly || {
  echo "backup_to_s3: NOT in S3 tonight: anything (the first upload did not land)"
  exit 1
}
rm -f "$TMP/ml_csvs-$D.tar.gz"
# What the site has published (2026-12-01): the reports and articles tables.
# Their text is written once by the article writer, the Mac's predictions.db
# and the copy pushed to the server were the only two places it lived, and
# both change together every night. About 5 MB before gzip.
if sqlite3 "$PRED_DB" ".timeout 60000" "
    ATTACH '$TMP/written-$D.db' AS b;
    CREATE TABLE b.reports  AS SELECT * FROM reports;
    CREATE TABLE b.articles AS SELECT * FROM articles;
    DETACH b;"; then
  gzip "$TMP/written-$D.db"
fi
put "$TMP/written-$D.db.gz" nightly
rm -f "$TMP/written-$D.db" "$TMP/written-$D.db.gz"
# Seller Portal price exports (CSV nights, 2026-10-17): the archived gz files,
# the raw price source, ~23 MB a night. Since 2026-11-29 they are kept for
# good under csv-archive/ (no expiry rule on that prefix) and stay on the Mac
# for 30 days only: they were adding 0.7 GB a month here, and the copy under
# nightly/csv/ expired after 30 days, so the Mac held the only old ones.
# sync sends whatever the bucket lacks, tonight's files or a missed night's.
CSV_ARCH="$ONEPIECE/tcg_exports/archive"
$AWS s3 sync "$CSV_ARCH/" "$DEST/csv-archive/" --exclude '*' --include '*.csv.gz' \
  --size-only --storage-class STANDARD_IA --only-show-errors || MISSING+=("csv-archive (the sync failed)")
# A local file goes only once the bucket holds one of the same size.
for f in $(find "$CSV_ARCH" -name '*.csv.gz' -mtime +30 2>/dev/null); do
  want=$(stat -f %z "$f")
  got=$($AWS s3api head-object --bucket $BUCKET \
        --key "pipeline/csv-archive/$(basename "$f")" --query ContentLength --output text 2>/dev/null)
  if [ -n "$want" ] && [ "$got" = "$want" ]; then rm -f "$f"; else echo "(kept $f: not confirmed in S3)"; fi
done

# Friday UTC = the Thursday-evening run (2026-09-20 twice-weekly cadence).
# Catch-up: when the newest crawl record in the bucket is more than a week
# old, a Friday was missed (11-20: the upload timed out; nothing ran again
# until the next Friday), so tonight makes the weekly set whatever the day.
newest=$($AWS s3api list-objects-v2 --bucket $BUCKET --prefix pipeline/weekly/pc_crawl- \
         --query 'sort_by(Contents,&Key)[-1].Key' --output text 2>/dev/null | sed -E 's/.*pc_crawl-([0-9-]{10}).*/\1/')
overdue=0
if [[ "$newest" == 20[0-9][0-9]-[0-9][0-9]-[0-9][0-9] ]]; then
  age=$(( ( $(date -u -j -f %Y-%m-%d "$D" +%s) - $(date -u -j -f %Y-%m-%d "$newest" +%s) ) / 86400 ))
  [ "$age" -gt 7 ] && { overdue=1; echo "weekly set overdue: the newest crawl record in S3 is $newest ($age days)"; }
fi
if [ "$(date -u +%u)" = "5" ] || [ "${1:-}" = "--weekly" ] || [ $overdue = 1 ]; then
  echo "--- weekly: crawl history, sales counts + catalogs ---"
  # One file at a time (dump, gzip, upload, delete), so the temp folder never
  # holds two of them: the crawl record is about 5 GB before gzip.
  if sqlite3 "$PC_DB" ".timeout 600000" "
      ATTACH '$TMP/pc_crawl-$D.db' AS b;
      CREATE TABLE b.graded_price_history AS SELECT * FROM graded_price_history;
      CREATE TABLE b.tcg_nm_history       AS SELECT * FROM tcg_nm_history;
      CREATE TABLE b.pricecharting        AS SELECT * FROM pricecharting;
      CREATE TABLE b.tcg_sku_map          AS SELECT * FROM tcg_sku_map;
      CREATE TABLE b.tcg_csv_base         AS SELECT * FROM tcg_csv_base;
      CREATE TABLE b.tcg_csv_imports      AS SELECT * FROM tcg_csv_imports;
      DETACH b;"; then
    gzip "$TMP/pc_crawl-$D.db"
  fi
  put "$TMP/pc_crawl-$D.db.gz" weekly
  rm -f "$TMP/pc_crawl-$D.db" "$TMP/pc_crawl-$D.db.gz"
  # The weekly sales counts (2026-12-01): 53M rows, about 3.7 GB before gzip
  # and 0.65 GB after. tcg_sales_scan says when each card was last counted.
  if sqlite3 "$PC_DB" ".timeout 600000" "
      ATTACH '$TMP/pc_sales-$D.db' AS b;
      CREATE TABLE b.tcg_sales_history AS SELECT * FROM tcg_sales_history;
      CREATE TABLE b.tcg_sales_scan    AS SELECT * FROM tcg_sales_scan;
      DETACH b;"; then
    gzip "$TMP/pc_sales-$D.db"
  fi
  put "$TMP/pc_sales-$D.db.gz" weekly
  rm -f "$TMP/pc_sales-$D.db" "$TMP/pc_sales-$D.db.gz"
  for f in $ONEPIECE/*_cards.db; do
    gzip -c "$f" > "$TMP/$(basename "$f" .db)-$D.db.gz"
    put "$TMP/$(basename "$f" .db)-$D.db.gz" weekly
    rm -f "$TMP/$(basename "$f" .db)-$D.db.gz"
  done
fi
if [ ${#MISSING[@]} -gt 0 ]; then
  echo "backup_to_s3: NOT in S3 tonight: ${MISSING[*]}"
  echo "=== backup_to_s3 ended with ${#MISSING[@]} file(s) missing $(date '+%T') ==="
  exit 1
fi
echo "=== backup_to_s3 done $(date '+%T') ==="
