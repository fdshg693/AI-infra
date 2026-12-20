"""Copy the VM-era daily logs from Azure Blob to S3 ``archive/`` and check every date.

Run ``just archive-import``; it can be repeated, and only copies dates S3 does not have.
Nothing is deleted, and an S3 object that differs from Azure is reported, not replaced.
Exits with 1 unless every date matches. Removed together with the Azure archive.

For each UTC date:
- the Azure blob has as many lines and bytes as its ``_status`` marker says
- the bytes read back from S3 have the same sha256 as the ones read from Azure
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import logs
import manage

sys.path.insert(0, str(manage.ROOT / "docker" / "archive-exporter"))
import archive_logs  # noqa: E402


def s3_key(day: date) -> str:
    return f"archive/{archive_logs.blob_key(day)}"


def copy_day(container, s3, bucket: str, day: date, *, stored: bool) -> tuple[int, str]:
    """The number of entries, and what is wrong ("" when the date matches)."""

    data = container.download_blob(archive_logs.blob_key(day)).readall()
    marker = json.loads(container.download_blob(archive_logs.status_key(day)).readall())
    entries = gzip.decompress(data).count(b"\n")
    if (entries, len(data)) != (marker["entries"], marker["bytes"]):
        return entries, (
            f"Azure has {entries} entries / {len(data)} bytes, "
            f"_status says {marker['entries']} / {marker['bytes']}"
        )
    if not stored:
        s3.put_object(
            Bucket=bucket,
            Key=s3_key(day),
            Body=data,
            ContentType="application/gzip",
            IfNoneMatch="*",
        )
    copied = s3.get_object(Bucket=bucket, Key=s3_key(day))["Body"].read()
    if hashlib.sha256(copied).digest() != hashlib.sha256(data).digest():
        return entries, "the S3 object differs from Azure"
    return entries, ""


def main() -> None:
    container = archive_logs.open_container()
    s3, bucket = logs.connect()
    azure = archive_logs.scan_archive(container)
    before = {item.day for item in logs.list_kind(s3, bucket, "archive")}

    problems = {
        day: "the blob or its _status is missing"
        for day, entry in azure.items()
        if not (entry.has_blob and entry.ok)
    }
    days = sorted(azure.keys() - problems.keys())
    with ThreadPoolExecutor(8) as pool:
        results = pool.map(
            lambda day: copy_day(container, s3, bucket, day, stored=day in before), days
        )
        total = 0
        for day, (entries, problem) in zip(days, results, strict=True):
            total += entries
            if problem:
                problems[day] = problem

    after = {item.day for item in logs.list_kind(s3, bucket, "archive")}
    for day in after ^ azure.keys():
        problems.setdefault(day, "only in S3" if day in after else "not in S3")
    if azure:
        first, last = min(azure), max(azure)
        for day in archive_logs.daterange(first, last):
            if day not in azure:
                problems[day] = "no export for this date"
        print(f"{first} .. {last}: Azure {len(azure)} dates, S3 {len(after)} dates")
    print(f"{len(days)} dates read, {total} entries, {len(after - before)} newly copied")
    for day, problem in sorted(problems.items()):
        print(f"MISMATCH {day}: {problem}")
    if problems or not azure:
        sys.exit("error: not every date matches; keep the Azure archive")
    print("every date matches")


if __name__ == "__main__":
    main()
