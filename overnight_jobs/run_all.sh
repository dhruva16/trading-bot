#!/bin/bash
# Job A, then Job B (skipped if A hit the usage limit), then the morning report. Safe to re-run.
cd "$(dirname "$0")"
PY=../.venv/bin/python
mkdir -p ../results/logs
rm -f ../results/logs/STOPPED.json ../results/logs/ALL_DONE
echo "=== start $(date) ==="
$PY job_a.py
if [ -f ../results/logs/STOPPED.json ]; then
  echo "Job A stopped on a limit: skipping Job B"
else
  $PY job_b.py
fi
$PY report.py
echo "=== done $(date) ==="
touch ../results/logs/ALL_DONE
