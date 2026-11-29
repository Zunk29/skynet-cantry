"""Download the public sources; preserve failures and hashes in archive_manifest.json."""
import concurrent.futures
import datetime
import hashlib
import json
from pathlib import Path
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent


def download(source):
    record = {"id": source["id"], "url": source["url"],
              "checked_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    try:
        url = urllib.parse.quote(source["url"], safe=":/?=&%")
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read()
            record.update(http_status=response.status, final_url=response.url,
                          content_type=response.headers.get("Content-Type", ""))
        if source["file"].endswith(".pdf") and not data.startswith(b"%PDF"):
            raise ValueError("Response is not a PDF")
        target = ROOT / "sources" / source["file"]
        target.write_bytes(data)
        record.update(file="sources/" + source["file"], bytes=len(data),
                      sha256=hashlib.sha256(data).hexdigest(), status="downloaded_unreviewed")
    except Exception as exc:
        record.update(status="failed", error=str(exc))
    return record


if __name__ == "__main__":
    sources = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    assert len({s["id"] for s in sources}) == len(sources)
    assert all(urllib.parse.urlsplit(s["url"]).scheme == "https" for s in sources)
    assert all(Path(s["file"]).name == s["file"] for s in sources)
    (ROOT / "sources").mkdir(exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        records = list(executor.map(download, sources))
    (ROOT / "archive_manifest.json").write_text(
        json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    for record in records:
        print(record["id"], record["status"], record.get("bytes", record.get("error")))
