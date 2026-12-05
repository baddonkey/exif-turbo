# AI Runtime Benchmark

## Duplicate scans and local evaluation

Visual duplicate scans use a trained Vec1 approximate nearest-neighbor (ANN)
index. Training starts automatically on the scan worker when needed and can be
canceled. The sole exact-search exception is a whole index with fewer than 128
vectors; larger indexes do not silently fall back to an exact scan. Index
generation changes fail or invalidate the scan.

For each scoped image, ANN retrieves a bounded set of distinct candidate
images. Native cosine distance then exactly reranks every stored combination
of query and candidate views. The default 5 nearest neighbors (integer range
1–1,000) are selected before the similarity cutoff. Reverse-direction
discoveries are canonicalized per scan, so incoming discoveries can give an
image more than K matches; connected families are not capped. Scores, winning
views, profile, revision and family membership are persisted. An exact
representative-to-member audit flags failed or unknown checks without removing
accepted edges or establishing an all-pairs clique.

The internal `nprobe` fraction defaults to 0.08; it is tunable through the
duplicate-search API and evaluation CLI, not a GUI setting. A 99% candidate
retention rate against an exact oracle is a **tuning target**, not a measured
or certified result. Similarity cutoffs are experimental, uncalibrated scores,
not probabilities. No representative labeled corpus is available to establish
accuracy, and no duplicate-scan speed claim follows from the older benchmarks
below.

### Local review sample

[`evaluate_duplicates.py`](../scripts/evaluate_duplicates.py) exports a local
sample and evaluates reviewed labels. It prompts for the database password;
use an existing database and compatible Vec1 extension. For example:

```powershell
python scripts\evaluate_duplicates.py export --db PATH_TO_DB --extension PATH_TO_VEC1 --output PATH_TO_MANIFEST.json
python scripts\evaluate_duplicates.py evaluate --db PATH_TO_DB --extension PATH_TO_VEC1 --manifest PATH_TO_MANIFEST.json --output PATH_TO_REPORT.json
```

The chosen JSON files are plaintext and can contain sensitive image paths,
fingerprints and index information; protect them accordingly. No original media
is copied. Export options include `--anchors` (default 100), `--neighbors`
(5), `--hard-negatives` (5), `--similarity` (0.90), `--nprobe` (0.08), and
`--seed` (20261204). Export samples the full eligible indexed still-image scope,
including ANN candidates, exact threshold-qualified matches and hard negatives.
It can require substantial exact-search work.

Review the manifest locally: change each sample's `label` from `pending` to
`duplicate`, `not_duplicate`, or `unsure`; optionally add the documented
`strata` tags for copies, edits, crops, hard negatives and scope density. Leave
paths, fingerprints, profile, revision and oracle evidence unchanged.
Evaluation checks index and file freshness. It groups related samples into
family-aware calibration and held-out splits to avoid leaking connected images
between them; a small or connected sample may not populate both splits.

The report separates candidate retention against a sampled, full-scope exact
oracle from human-labeled semantic precision and recall at the cutoff. Pending
and unsure labels are not treated as positive or negative. This convenience
sample is not a probability sample and cannot establish library-wide accuracy
or confidence; a target flag in a report is not certification.

### Synthetic duplicate benchmark

[`benchmark_vec1_ann.py`](../scripts/benchmark_vec1_ann.py) exercises the
production candidate API against reproducible synthetic families. For example:

```powershell
python scripts\benchmark_vec1_ann.py --extension build\vec1\vec1.dll --work-dir build\duplicate-ann-benchmark --vectors 200000 --views 5 --anchors 8 --neighbors 5,20 --nprobes 0.08,0.25 --thresholds 0.90 --family-size 8 --scan-images 64
```

This means 200,000 vectors for 40,000 images, not 200,000 images. The JSON
report separates training/rebuild, full-scope sampled oracle queries,
candidate retrieval plus built-in reranking, standalone pair checks, and
memory. It also runs the complete duplicate service on a bounded image-set
scope (`--scan-images`, default 64; 0 disables it), including fingerprints,
review evidence, persisted families and representative audits. That scan's
timings include profiling overhead; cumulative function times overlap.
The harness end-to-end time is not a full-library duplicate-scan measurement.

The script creates synthetic files in an exclusively owned directory and
always cleans up those media files. It also removes its database unless
`--keep-database` is selected.
Neighbor, probe and threshold lists are tunable. Bucket count follows the
production training policy; this harness does not override it. Dense synthetic
families intentionally demonstrate that a small neighbor budget can miss
threshold-qualified pairs. They cannot establish real-image precision or recall.

#### Recorded synthetic scale check

A Windows run used 200,000 512-dimensional vectors for 40,000 images with five
views each, eight-image synthetic families, eight sampled anchors, similarity
0.90 and 256 trained buckets. Other validation work was active, so timings are
diagnostic rather than isolated performance guarantees. Training took 20.63 s.

| Neighbors | Probe fraction | Candidate p50 | Candidate p95 | Exact-oracle candidate retention |
|---:|---:|---:|---:|---:|
| 5 | 0.08 | 967 ms | 1,112 ms | 71.4% |
| 20 | 0.08 | 1,082 ms | 1,108 ms | 100% |
| 5 | 0.25 | 3,185 ms | 3,441 ms | 71.4% |
| 20 | 0.25 | 3,201 ms | 3,398 ms | 100% |

Candidate times include exact reranking across stored views. The default
five-neighbor budget missed the 99% retention target in these deliberately
dense families; the 100% rows do not establish completeness on real images.
A separate full-service scan of a 64-image set in the same large index took
42.68 s including profiling, produced 186 original matches in eight families,
and completed 64 representative checks with no failed/unknown audits or scan
issues. This was not a full scan of all 40,000 images.

## Model loading

AI first checks the local model cache without network access, then retries
online if assets are missing. The cache check restores both Hugging Face HTTP
sessions and Transformers' cached offline state before retrying. Explicit
offline settings remain respected. Restart the application after updating to
clear offline state left by an earlier failed scan.

Image scanning and text search use separate assets. If the image weights are
cached but the text tokenizer vocabulary is missing, the first AI/Hybrid search
downloads the tokenizer. Missing-vocabulary failures during the cache check
also trigger this retry, including Transformers' fast-tokenizer conversion
error (`'NoneType' object has no attribute 'endswith'`). Existing image vectors
do not need to be re-indexed for this fix.

## Current Vec1 benchmark

The current benchmark uses an encrypted Vec1 database and synthetic image paths
and vectors. Supply the path to a compatible Vec1 extension binary:

```powershell
.\.venv\Scripts\python.exe scripts/benchmark_ai_search.py --extension PATH --images 10000 --repeats 20
```

The script prints JSON to standard output. It reports indexing time, search
latency percentiles, database size, and process RSS where available. It does
not encode original images or measure end-to-end application performance.

On Windows, a pre-query-optimization run with 10,000 synthetic images, five
512-dimensional vectors per image, 20 warm searches, top 800 and threshold -1
measured p50/p95 of 2,640.61/3,578.35 ms. Insertion took 6.12 s and the
encrypted database occupied 216,760,320 bytes. After choosing a vector-first
query plan for broad scopes, a separate run of the same benchmark measured
p50/p95 of 1,083.34/1,623.30 ms, insertion of 9.93 s, and 216,858,624 bytes.
RSS was unavailable. Both runs had other work active; they are not directly
comparable to the historical FAISS measurements below or to end-to-end
application latency. The proposed latency target has not been demonstrated.

## Historical FAISS results

The remaining sections describe the former FAISS implementation and its
historical synthetic benchmarks. FAISS is no longer the application backend.
Implementation details, compatibility statements, commands, and performance
figures below describe that earlier work, not the current Vec1 runtime.
The old benchmark harness and its options are not the current benchmark.

## Phase 4: Date Eligibility and Facets

Non-empty AI queries now search date-eligible paths for the capped display
results. The 2,000-image limit is applied after folder, extension, enabled-folder,
and date eligibility, preserving image-level max pooling and similarity ranking.
An independent uncapped semantic search supplies timeline paths without the
selected dates. Counts therefore represent all threshold-qualified images in
the folder/format scope, not a top-2,000 sample. Empty AI queries retain their
existing all-in-scope behavior with dates applied to displayed rows.

Exact uncapped facets can search every vector and allocate a larger result set;
the Phase 2/3 top-2,000 benchmark does not measure this additional facet work.
Facet optimization or approximation is not included in this correctness fix.

Phase 2 retains the exact five-view, 512-dimensional float32 FAISS index. It
changes bookkeeping and search repository lifetime, not retrieval semantics or
the embedding model. Date filtering and timeline facet changes remain separate.

## Runtime Ownership

Each application controller owns an `AiSearchSession`. Searches lease its
validated, read-only snapshot; a lock serializes loads and searches against
invalidation and close. Scans use separate mutable repositories and publish
encrypted snapshots by atomic replacement, so an active search can finish using
its previous complete generation. The next search loads the replacement.

Generation checks inspect file identity, size, modification time, and change
time for vectors, mappings, metadata, encrypted snapshots, and wrapped keys.
Unchanged generations are not decrypted, deserialized, or checksummed again.
Replacement, deletion, key changes, and explicit invalidation evict cached data;
failed validation never returns results from the previous cached generation.
These checks detect ordinary storage changes, not adversarial manipulation of
filesystem metadata. New generations still undergo integrity/authentication
validation. Password changes invalidate the cache. Closing joins workers,
releases the session, and rejects late leases. Sessions are not global and are
not reused across database controllers.

Batch duplicate checks consult the existing per-image view rows rather than
constructing a set of every vector row for every batch. This requires no second
full-index membership set. Appends, reloads, resets, and folder removal keep the
path map consistent.

## Historical benchmark method

The historical harness used fresh processes. Its deterministic seed was 42,
batches contained 256 images, and every image had
five normalized synthetic vectors. FAISS uses one CPU thread. Each search
returns up to 2,000 unique images with threshold 0; cached and reloaded results
must have identical paths, ranking, and scores. Each reported search median
uses three repetitions. No model, source image, SQLite hydration, GUI rendering,
filter-path lookup, or GPU is involved. "Cold" means a new repository/session,
not an operating-system disk-cache flush.

The benchmark times optimized appends and separately reconstructs/checks the
old whole-index row set before each batch. Their sum is a modeled legacy append
baseline, not a run of the previous release. Embedding generation is excluded
from append times. Peak RSS covers the entire fresh benchmark process, including
save verification, modeled bookkeeping, reloads, and cached searches; it is not
steady-state application memory or an isolated comparison of allocation peaks.

## Measurements

Measured on Windows 11 (build 26300), Intel Family 6 Model 154, 10 logical CPUs,
16 GB RAM, Python 3.13.14, FAISS 1.14.3. Times and memory are hardware/workload
observations, not release guarantees.

| Images | Storage | Disk MB | Append s | Old scan overhead s | Reload search ms | Session cold ms | Session warm ms | Peak RSS MB |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10,000 | Plaintext | 106.3 | 0.123 | 0.160 | 283 | 259 | 18 | 391 |
| 10,000 | Encrypted | 106.3 | 0.119 | 0.150 | 431 | 536 | 24 | 820 |
| 100,000 | Plaintext | 1,063.3 | 1.532 | 17.141 | 3,049 | 2,626 | 96 | 3,360 |
| 100,000 | Encrypted | 1,063.3 | 1.494 | 17.248 | 4,334 | 3,783 | 73 | 7,672 |

MB denotes decimal megabytes. Raw vectors occupy 102.4 MB at 10k images and
1,024 MB at 100k images before mappings, model memory, or temporary allocations.
The cached snapshot remains resident until generation replacement or close;
scanning concurrently may retain both a search snapshot and a mutable scan
index. Encryption still assembles/verifies complete snapshots in memory.
At 100k images, saving took 3.64 s for plaintext and 8.03 s for encrypted
storage; encrypted peak RSS reached 7.67 GB. Use an adequately provisioned
machine for the 100k encrypted benchmark. Warm timing differences between
storage modes reflect run variability, not faster search from encryption.
Compression, bounded-memory persistence, and any approximate index selection
belong to Phase 3. These synthetic results do not establish end-to-end
large-library search performance.

## Phase 3: Lower-Copy Exact Persistence

Phase 3 retains `IndexFlatIP`, all five views, float32 scores, and model
fingerprints. Encrypted saves now process 1 MiB chunks rather than assembling
the full plaintext payload, ciphertext, and decrypted verification copies.
Verification authenticates and hashes the staged file without retaining it.
Loads split decrypted chunks into their component buffers rather than assembling
and then slicing a second full plaintext snapshot. FAISS serialization is passed
as a memory view rather than copied to another full-size Python byte string.
Migration verification no longer loads the entire snapshot into memory.

The `ETAI1` snapshot format is unchanged. Old snapshots remain readable, and
the previous reader can read newly written snapshots. No rebuild or on-disk
migration is required for this change. Atomic ciphertext-only publication,
password wrapping, authentication-before-use, and fail-closed error handling
are preserved. An unauthenticated framing error is deferred until the GCM tag
has been verified, so header tampering cannot become a rebuildable format error.

This is lower-copy persistence, not constant-memory indexing. FAISS's live
index and its serialized representation still occupy memory; loaded index bytes,
mapping dictionaries, model memory, and concurrently active snapshots also remain.
Save/load speed may trade off against reduced peak allocation. Exact score and
ranking compatibility is the acceptance gate, rather than adopting lossy
compression to meet a memory target without real-image quality evidence.

Fresh-process encrypted measurements using the same Phase 2 harness and machine:

| Images | Phase | Peak RSS MB | Save s | Reload/search median ms | Warm search median ms |
| ---: | --- | ---: | ---: | ---: | ---: |
| 10,000 | Phase 2 | 820 | 0.654 | 431 | 24 |
| 10,000 | Phase 3 | 393 | 0.895 | 667 | 18 |
| 100,000 | Phase 2 | 7,672 | 8.028 | 4,334 | 73 |
| 100,000 | Phase 3 | 3,364 | 5.599 | 5,439 | 76 |

Peak process RSS fell about 56% at 100k images. The 100k save was faster, but
reload/search was slower in this run; chunk processing and allocation strategy
trade latency for reduced memory pressure. Warm exact-search results matched
reloaded results. Disk sizes were unchanged (106.3 MB and 1,063.3 MB).
These are single-machine observations with three search repetitions, not
statistical release guarantees or isolated save/load memory peaks. In-memory
model weights, source decoding, and concurrent scan/search residency remain
outside the synthetic workload.

### Compression Evaluation

The historical harness compared FAISS float16 and 8-bit scalar quantization
against the exact reference. The
candidate path max-pools all five views per image and reports image recall at
100, maximum score error, threshold eligibility changes at 0.18/0.20/0.22,
and serialized vector size. Queries and embeddings are independent synthetic
normalized vectors; this does not certify semantic relevance or threshold
stability for real image collections. Full-population candidate query timings
are not comparable to the production top-2,000 search timings.

At 10k images and five queries, float16 halved serialized vector bytes and
retained 100% mean image recall at 100, but changed image scores by up to
0.000039. Scalar8 reduced vector bytes to one quarter, achieved 98.8% recall,
and changed scores by up to 0.001953. Neither changed threshold eligibility in
that small synthetic sample. Both are lossy; neither is enabled in production.
At 100k images, float16 used 512.0 MB of serialized vectors with 100% mean
recall and maximum score error 0.000048. Scalar8 used 256.0 MB with 98.6%
recall and maximum score error 0.008576; one image/query eligibility pair changed
at each of the three thresholds. The exact reference used 1,024.0 MB.
Product quantization and approximate nearest-neighbor adoption are deferred
until a representative relevance corpus and quality tolerances are approved.

The same benchmark measures mapping alternatives. At 10k images the current
mapping was 3.879 MB, zlib-compressed JSON was 0.268 MB, and a compact ordered
five-view mapping was 0.340 MB. The ordered representation assumes every image
has every view and cannot represent arbitrary partial/legacy rows as-is.
Mapping-only savings are small beside 102.4 MB of raw vectors and do not reduce
the live FAISS index. No mapping format change is included in this phase.
At 100k images the mapping sizes were 39.289 MB for current JSON, 2.664 MB
for zlib-compressed JSON, and 3.400 MB for the restricted compact representation.