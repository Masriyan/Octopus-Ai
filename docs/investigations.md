# Offline Investigations MVP

Service ini mengubah evidence lokal menjadi finding triage yang dapat ditelusuri.
Tidak ada network request, LLM, decoding/execution payload, shell execution,
atau automatic secret upload. Evidence dapat mengandung secret; operator tetap
bertanggung jawab atas import, akses database, dan distribusi export.

## Integration

Router sudah terpasang di `backend/main.py`; endpoint tersedia pada server utama.

```python
from investigation_api import router as investigation_router

app.include_router(investigation_router)
```

Tidak membutuhkan perubahan startup hook. `InvestigationStore` melakukan lazy
initialization saat operasi pertama, menggunakan
`Path(config.get_data_dir()) / "investigations.sqlite3"`. Import modul router tidak
membuka database atau mengimpor `main`. Untuk test, gunakan
`InvestigationStore(db_path)` dan override dependency `investigation_api.get_store`.

## Endpoints

Prefix: `/api/investigations`.

| Method | Path | Input / output |
| --- | --- | --- |
| POST | `` | JSON `{"title":"Host triage","description":"Local evidence"}`; 201 investigation |
| GET | `` | `limit=50` (1..100), `offset=0`; daftar investigation |
| GET | `/{id}` | Metadata investigation |
| POST | `/{id}/evidence` | Multipart tepat satu `file` dan satu `format` (`json` atau `jsonl`); 201 metadata evidence |
| POST | `/{id}/analyze` | Body opsional `{}` atau `{"rule_version":"powershell-encoded-command-v1"}`; run dan findings |
| GET | `/{id}/report` | JSON investigation, notice, verified manifest, manifest SHA256, runs/findings, events |
| GET | `/{id}/export/markdown` | Attachment `investigation.md`, `text/markdown`, report JSON dalam fenced block |

Contoh import dan analisis secara eksplisit. Semua route `/api/investigations`
memerlukan session token (`X-Octopus-Token`, isi `data/.session_token`), sama
seperti API lainnya:

```sh
AUTH="X-Octopus-Token: $(cat data/.session_token)"
curl -X POST http://127.0.0.1:8000/api/investigations -H "$AUTH" \
  -H 'Content-Type: application/json' -d '{"title":"Local triage"}'
curl -X POST http://127.0.0.1:8000/api/investigations/CASE_ID/evidence -H "$AUTH" \
  -F format=jsonl -F file=@events.jsonl
curl -X POST http://127.0.0.1:8000/api/investigations/CASE_ID/analyze -H "$AUTH" \
  -H 'Content-Type: application/json' -d '{}'
```

`file.filename` hanya metadata, tidak pernah digunakan sebagai filesystem path.
Nama seperti `../../events.json` tidak menyebabkan file dibuat di lokasi tersebut.
Nama dibatasi 255 karakter, tanpa control characters. Format dipilih eksplisit,
bukan berdasarkan extension atau MIME file.

## Evidence Contract

- Maksimum file 2 MiB (2,097,152 bytes), termasuk whitespace asli.
- Maksimum seluruh multipart 2 MiB + 64 KiB, diperiksa dari stream sebelum multipart parsing/spooling, tidak bergantung pada Content-Length.
- Multipart maksimal satu file dan satu field; field dibatasi 1 KiB.
- JSON berupa object tunggal atau array nonempty berisi object saja.
- JSONL berupa satu object per nonblank line; blank lines diabaikan.
- Maksimum 10,000 records per file; nesting maksimum 64 level, dihitung dari setiap record.
- UTF-8 wajib; malformed JSON, duplicate keys, lone Unicode surrogates, `NaN`, `Infinity`, `-Infinity`, dan overflow seperti `1e999` ditolak.
- Per investigation: maksimum 50 file, 20 MiB original bytes, dan 50,000 records.
- Title maksimal 200 karakter, description 2,000; input string metadata tidak boleh mengandung control characters.

Original bytes disimpan verbatim sebagai SQLite BLOB bersama SHA256, jumlah bytes,
format, jumlah record, dan timestamp UTC berakhiran `Z`. IDs menggunakan UUID4.
Tidak ada deduplication import: import ulang menghasilkan evidence ID baru.

## Analysis Semantics

Rule `powershell-encoded-command-v1` mencari executable token `powershell` atau
`pwsh` (case-insensitive, optional `.exe` dan path tanpa whitespace) di field
top-level `CommandLine` dan `command_line`, lalu flag encoded-command setelahnya.
Quoted executable paths dapat mengandung spasi, termasuk instalasi PowerShell 7.
Flag yang didukung adalah `-e`, `-ec`, dan prefix `-en` sampai `-encodedcommand`.
Ini regex triage, bukan parser shell: obfuscation,
Unicode dash, nested fields, atau syntax lain dapat terlewat. Quoted command text
atau benign administrative usage dapat menghasilkan false positive. Payload
tidak didecode dan keberadaan/validitas payload tidak dibuktikan.

Satu finding dibuat per evidence record yang cocok, meskipun kedua field cocok.
Finding menyimpan `evidence_id`, `record_index` zero-based (urutan object, bukan
physical JSONL line number), serta `matched_fields`. Label selalu `suspicious`,
bukan proven malicious; `T1059.001` hanya ATT&CK candidate. Tidak ada confidence
score buatan. Tidak ada finding bukan berarti host/evidence aman.

Analisis harus dipicu eksplisit. Semua evidence diverifikasi SHA256, ukuran, dan
record count sebelum rule berjalan, termasuk sebelum mengembalikan cached run.
Snapshot mencakup manifest evidence terurut menurut ID. Reanalysis dengan
snapshot dan rule version sama mengembalikan run/finding IDs identik tanpa event
baru. Import evidence tambahan menghasilkan run baru atas seluruh evidence;
run lama tetap disimpan. Findings lintas run tidak boleh dijumlahkan sebagai
kejadian unik. UUID dan timestamps baru tidak dimaksudkan reproducible lintas
database; keputusan rule dan reuse run pada snapshot yang sama bersifat stabil.

## Integrity And Errors

Mutasi evidence, run, findings, dan event memakai transaksi SQLite serta foreign
keys. Kegagalan membatalkan seluruh operasi, bukan meninggalkan partial run.
Case queries di-scope oleh investigation ID; foreign keys finding mengikat run
dan evidence pada investigation yang sama. Transaksi serializing
`BEGIN IMMEDIATE` menjaga snapshot selama analysis/export dan mencegah duplicate
run dari concurrent reanalysis.

Export memverifikasi original bytes serta run manifest dalam transaksi sebelum
menghasilkan output. Manifest berisi metadata, SHA256, ukuran, dan record count;
original evidence contents tidak disertakan. `manifest_sha256` adalah SHA256 dari
JSON manifest dengan sorted keys, compact separators, dan default ASCII escaping
Python. Markdown membungkus report JSON dalam fence dinamis supaya metadata
tidak menjadi active Markdown/HTML.

- `400`: malformed evidence/multipart, format tidak didukung, metadata invalid.
- `404`: investigation tidak ada.
- `413`: batas ukuran, record count, nesting, atau kapasitas case terlampaui.
- `409`: belum ada evidence untuk analysis, integrity verification gagal, atau database sedang terkunci setelah timeout.
- `422`: validasi Pydantic pada JSON request atau query parameter gagal, sesuai konvensi FastAPI.

## Limitations

Tidak ada authentication/authorization baru. Case isolation bukan kontrol akses:
siapa pun yang dapat mengakses API dapat list/read/import/analyze semua case.
Integrator harus menambahkan auth, pembatasan exposure, request rate limits, dan
deployment body limits sebelum multi-user atau remote deployment.

SQLite ini bukan immutable storage, bukan signed chain of custody, dan bukan
bukti integritas terhadap penyerang yang bisa mengubah database sekaligus hash.
Hash tidak menjamin keaslian sumber evidence. Events dan findings tidak memiliki
signature; tidak semua database corruption dapat dipetakan ke respons 409.
Tidak ada encryption at rest, retention/deletion API, global disk quota, atau
cross-case deduplication. Total investigation tidak dibatasi; operator harus
mengelola kapasitas disk dan backup. Reads memakai transaksi write-lock untuk
kesederhanaan snapshot MVP sehingga throughput terbatas.

## Tests

```sh
cd backend && PYTHONDONTWRITEBYTECODE=1 ../venv/bin/python -m pytest tests/test_investigations.py -q
```

Tests memakai temporary SQLite, service offline, dan router pada isolated FastAPI
TestClient tanpa import `main`: happy path, parsing, limits, case isolation,
tampering, rollback, deterministic rule, reanalysis reuse, dan Markdown escaping.
