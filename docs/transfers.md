# File transfers

`kaggle_transfer` works with files under `/kaggle/working`. The `local` path
belongs to the machine running the MCP server. A completed job reports the
number of bytes, SHA-256, elapsed time, and end-to-end throughput in MiB/s.
Transfer to an existing destination replaces it atomically after the transfer
succeeds.

## Jupyter

Omit `relay` to use the signed Jupyter proxy with either Internet setting.
Downloads stream binary data. Uploads use 8 MiB chunks through the Contents
API, with a 1 MiB fallback if the server rejects the larger request. The
server verifies the staging file before moving it into place. The selected
session must be idle.

For synchronous copies, `kaggle_files` also streams regular downloads. Its
upload uses a single request with bounded memory and falls back to chunked
upload if the proxy returns HTTP 413. Use `kaggle_transfer` when you need to
poll progress or check the result with SHA-256.

```text
kaggle_transfer(direction="upload", session="<session>",
                path="data/input.tar", local="/path/to/input.tar", wait=0)
```

Poll `kaggle_job` until the job finishes. If the kernel disconnects during the
final move, inspect the destination and any staging path shown by
`kaggle_job(action="trace")` before retrying.

## HTTPS storage relay

For Internet-enabled notebooks, a relay stores the artifact temporarily so
the host and Kaggle can stream it over HTTPS. Transfer speed depends on both
endpoints and the storage provider. The data is uploaded once and streamed
down once. SHA-256 is computed as each leg streams. The result also reports
`put_seconds` and `get_seconds` to show which leg takes longer. These timings
include any Jupyter dispatch or verification work for the corresponding leg.

Generate a presigned PUT and GET for the same object in an existing
S3-compatible bucket. Use a unique object key for each transfer and an expiry
long enough for both legs. The requests use ordinary PUT and GET with a known
upload length and no service-specific request headers. Configure any storage
lifecycle policy that you need for cleanup.

Save both links in a private JSON file accessible to the MCP process.

```json
{
  "put_url": "https://storage.example.com/bucket/object?put-signature",
  "get_url": "https://storage.example.com/bucket/object?get-signature"
}
```

Pass the filename as `relay`. The destination copy is checked against the
source SHA-256 before replacing any existing file.

```text
kaggle_transfer(direction="download", session="<session>", path="outputs/model.bin",
                local="/path/to/model.bin", relay="/path/to/transfer.relay.json", wait=0)
```

Use a relay only for data permitted to leave the Kaggle environment by the
competition and dataset terms. Treat presigned URLs as temporary credentials.
