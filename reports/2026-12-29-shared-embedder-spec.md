# Shared Embedder: short spec for approval

Status: **signed off 2026-12-29 with six locks (section 9); step 1 is being built (section 10); nothing uses it yet.** Audited at main `b7f249b6ae`, 2026-12-29. Checklist line 184, Memory Sovereign `RC6`.

## 1. What it does

One small process turns text into vectors for the kernel and O+V. It starts when first needed and exits when idle, which gives all its memory back to macOS. Today each process loads its own copy, and some load a second, different model.

## 2. What was measured

This Mac, Python 3.11, CPU, offline, one runtime per process, 200 single short texts. Other work was running (load about 5), so treat small differences as noise.

| Runtime | Import + load | First text | Warm p50 / p95 | 32 mixed texts | Memory loaded / after | Same vectors as today? |
|---|---|---|---|---|---|---|
| fastembed, bge-small (today) | 396 + 91 ms | 28 ms | 7.6 / 15.9 ms | 565 ms | 283 / 339 MB | reference |
| **ONNX Runtime direct, bge-small** | 90 + 51 ms | 16 ms | 7.0 / 12.9 ms | 472 ms | 258 / 315 MB | yes, cosine 1.0 |
| ONNX Runtime + Core ML provider | 87 + 342 ms | 28 ms | 10.1 / 15.9 ms | 609 ms | 260 / 355 MB | yes, cosine 1.0 |
| PyTorch, all-MiniLM-L6-v2 | 5,395 + 1,750 ms | 144 ms | 5.3 / 6.6 ms | 127 ms | 367 / 425 MB | **no, cosine as low as 0.08** |

- **Start of the process to first vector: 160-175 ms** (8 starts, file cache warm). A start with the model not in the file cache was not measured.
- **Batch size drives memory:** eight 512-token texts took the process from 314 to 462 MB. Runtime options changed the loaded size by about 20 MB at most.
- **One vector on a local socket pair:** 1,536 bytes and 2 us as float32, against 7,784 bytes and 220 us as JSON. This was inside one process, without authentication.
- **Not measured:** a native Core ML conversion of bge-small (none exists on disk), and MiniLM on ONNX.

**Choice: ONNX Runtime with the `tokenizers` library, using the bge-small file already on disk.** Vectors match today's, nothing needs installing, and it needs neither PyTorch nor fastembed at run time.

**Does it earn its own process?** Yes by the `RC5` rule. It takes about 264 MB out of the kernel, against about 37 MB of fixed cost while it is up and 0 when idle. If O+V has the model loaded too, that second copy also goes.

## 3. The 11 files, and two more the audit found

"Live" means a real call path exists. Tokens is the model's own limit. No caller declares a latency budget today except the spatial router (3 s timeout), so the budgets are proposals.

| File | Verdict | Model today | Dim / norm / tokens | Budget |
|---|---|---|---|---|
| `governance/semantic_index.py` | **Live**: spatial route, voice memory, exemplars, O+V callers. Loaded in 20 of 20 logged sessions | bge-small | 384 / yes / 512 | 50 ms voice, 2 s background |
| `core/embedding_service.py` | **Live**: Oracle, long-term memory | MiniLM **or** bge, by free memory | 384 / yes / 256 or 512 | 2 s background |
| `neural_mesh/knowledge/shared_knowledge_graph.py` (found by the audit) | **Live**: loaded in 1 of 20 sessions | MiniLM | 384 / yes / 256 | 500 ms |
| `neural_mesh/knowledge/libraries.py` | Import helper for the row above | MiniLM | same | - |
| `neural_mesh/knowledge/semantic_memory.py` | **Live** path through the memory agent | MiniLM | 384 / to confirm / 256 | 500 ms |
| `intelligence/long_term_memory.py` | **Live** in O+V only. Its own direct loader is a second path: delete that part | MiniLM | 384 / to confirm / 256 | 2 s background |
| `core/ouroboros/oracle.py` (found by the audit) | **Live**, through `embedding_service` | as above | 384 / yes / 256 or 512 | 2 s background |
| `core/budgeted_loaders.py` | Delete `EmbeddingBudgetedLoader` only: its one user is `embedding_service` | MiniLM | - | - |
| `core/smart_context.py` | Probably dead: only the old `OuroborosEngine` calls it. Prove before deleting | MiniLM | - | - |
| `autonomy/trinity_knowledge_indexer.py` | Probably dead: called only by an old setup path and the RAG engine | MiniLM | - | - |
| `engines/rag_engine.py` | Probably dead: registered in a warm-up list, no load in 20 sessions; one caller asks for `get_rag_engine`, which does not exist | MiniLM | - | - |
| `vision/intelligence/semantic_cache_lsh.py` | Has callers in vision. Session A's area | MiniLM | - | - |
| `vision/lazy_vision_engine.py` | Has callers in vision. Session A's area | MiniLM | - | - |

**A real fault found:** `embedding_service` picks MiniLM or bge by how much memory is free. Both give 384 numbers, so nothing fails, but their vectors do not compare. One store can hold both kinds without anyone noticing.

**Stored vectors on this Mac:** Oracle 183,459; knowledge graph 1,596; semantic memory 2. None records which model made it.

## 4. Design

### 4.1 One vector space (lock 1)
- A `VectorSpace` is `(model_id, dim, normalized, max_tokens, pooling, weights digest)`. Every request names one and every reply carries it. A mismatch is an error, never a silent result.
- One model for everyone: bge-small. Voice memory and spatial scores stay as they are.
- MiniLM stores are rebuilt under a new collection name that includes the model. The old collection stays until the new one is complete and you agree to delete it.
- O+V's hashing fallback gets its own `model_id`, so it can never be compared with or stored beside bge vectors.

### 4.2 Process life (lock 2)
- Reuses `owned_process` (`RestartGovernor`, the readiness pipe, the child ledger), `spawn_seam`, `memory_budget_broker` for admission, `leases`, and a `memory_sovereign.observer.roles` entry.
- `ParentTether` is Swift. The Python match is `brainstem/parent_watch.py`, already used by `tethered_run`.
- The handshake, keys and frame authentication in `mac_audio_link.py` move to a shared module that both links use.
- **New code needed:** a peer-user check in Python (`LOCAL_PEERCRED` on macOS, `SO_PEERCRED` on Linux). Only the Swift side has one today.
- The first client that needs it starts it, under a lock, so the kernel and O+V share one. It is tied to the kernel, not to whoever asked first (section 9, lock 2).
- It exits after `idle_unload_s` with no request, or at once when the memory gate reaches `shed_level`, after the batch in hand.
- **Cold start:** speech onset sends a pre-warm (optional, by policy). A client waits at most its lane's timeout, off the event loop, then gets "not available". Callers already handle that: the spatial route passes on, and voice memory searches by words.

### 4.3 Lanes, batching, cache (lock 3)
- Two lanes, `interactive` and `background`. Interactive always goes next and never waits for a batch to fill.
- **A running batch must be interruptible.** 32 mixed texts took 472 ms, which would stall a voice turn. Background work is cut into slices of about `background_slice_ms`, sized from measured speed. If a voice request arrives, the slice is ended through ONNX Runtime's `terminate` and queued again. The benchmark must prove this before it is relied on.
- `max_batch_tokens` also bounds memory (section 2).
- The cache lives in the client, limited by bytes, so a hit needs no process at all. Keys are SHA-256 of `(vector space, text)`. I recommend SHA-256 over XXH3-64: a collision would return the wrong meaning, and hashing is not the slow part. No text is kept.
- Identical requests in flight share one computation.

### 4.4 Wire format (lock 4)
- The existing authenticated frame, with vectors in its binary part: a fixed header (`version, dtype, dim, count, normalized, model digest`), then little-endian float32, read with `np.frombuffer` over a `memoryview`.
- No float ever passes through JSON. A frame larger than `max_frame_bytes` is refused.

### 4.5 One-loader guard (lock 5)
- `tests/core/test_one_embedder_loader.py` parses every production file. It fails if anything outside the service imports `sentence_transformers` or `fastembed`, or opens an embedding model with `onnxruntime`, including `importlib` and string forms.
- It starts with a list of today's offenders that can only shrink, and ends empty.

## 5. Policy (`brain_selection_policy.yaml`, starting values)

```yaml
embedder:
  enabled: true
  space: {model_id: BAAI/bge-small-en-v1.5, dim: 384, normalized: true, max_tokens: 512, pooling: cls}
  idle_unload_s: 120
  shed_level: high            # memory_pressure_gate level
  prewarm_on: [speech_onset]  # empty: never
  start_timeout_s: 5
  lanes:
    interactive: {timeout_ms: 400, batch_window_ms: 0}
    background: {timeout_ms: 5000, batch_window_ms: 5}
  background_slice_ms: 25
  max_batch_size: 32
  max_batch_tokens: 1024
  max_frame_bytes: 4194304
  cache_bytes: 2097152        # about 1,300 vectors
  restart: {base_s: 0.5, cap_s: 30, limit: 5, window_s: 300}
```

A missing or malformed block means no embedder, said once. Voice still works, by words alone.

## 6. Must be true before it ships

| Check | Target |
|---|---|
| Cosine against today's vectors, on a fixed text set | >= 0.999 for every text |
| Spatial and voice-memory decisions on recorded turns | identical |
| Warm interactive request, client to vector | p95 no worse than the same request in the kernel today, measured side by side. Your 22.6 ms `spatial.embed` figure is the live reference |
| Transport alone, with authentication | p95 < 0.5 ms |
| Interactive p95 during a background burst | within 10 ms of quiet |
| Idle | process gone, 0 MB; the kernel never imports `onnxruntime` for embedding |
| Kill it in the middle of a request | caller answers within its timeout, next request works |
| Kernel event loop | no blocking call from the client |

Fail-first tests, functions of 30 lines or fewer, every mutant killed.

## 7. Order of work

1. Service, client, wire format, policy and guard list, with nobody using it.
2. Move `semantic_index` (voice, spatial, exemplars, O+V).
3. Replace `embedding_service`; move the knowledge graph, semantic memory, long-term memory and Oracle; rebuild their stores.
4. Delete what step 3 proves dead, with session A for the two vision files. The guard list becomes empty.

## 8. Decisions needed

1. **One model, bge-small, and rebuild the MiniLM stores?** Recommended: yes. The cost is Oracle's 183,459 entries: about 45 minutes of background CPU at the measured batch speed, more if its texts are longer. The other choice is serving both models, which roughly doubles the memory while both are loaded.
2. **Idle exit after 120 s?** Recommended: yes. A restart costs about 0.17 s, and speech onset hides it.
3. **Windows:** ship macOS and Linux first? Recommended: yes. Python on Windows has no matching socket and peer-user check, so until that is built Windows would search by words alone.

## 9. Operator locks, 2026-12-29

All three decisions in section 8 were approved as recommended.

1. *(The O+V removal's lock; see its own document.)*
2. **Tied to the kernel.** `parent_watch` watches the kernel's process, never O+V's, so O+V pausing or exiting cannot end the embedder under a voice turn, and a kernel crash still takes it down. O+V asks the kernel's embedder and never starts one that outlives the kernel. With no kernel running, O+V starts one tied to itself; a kernel that boots later starts its own and the first one exits when idle.
3. **Preemption is measured, not assumed.** Token-budgeted slices against `RunOptions.terminate`: voice p95 within 10 ms of quiet decides, then wasted work and memory growth.
4. **The Oracle rebuild** drops entries whose source file or symbol is gone before embedding anything; records each finished entry by `(content_hash, vector_space_digest)` so a restart continues; pauses for voice, `shed_level`, battery and heat; and switches over only at 100%. The old collection stays until the operator approves deleting it.
5. **Start-up.** A start with a cold file cache is measured. Pre-warm and requests share one start under one lock, so two processes cannot exist. `VectorSpace.weights_digest` is computed from the model and tokenizer files on disk, and is part of every cache key.
6. **`core/smart_context.py`** is re-checked after the O+V removal lands. The two `vision/` files are agreed with session A.

## 10. Step 1 as built, 2026-12-29 and 2026-12-30

Written: the vector space and its fingerprint, the policy section, the vector format, the two lanes, the ONNX engine, the client's cache and the one-loader guard (`backend/core/embedder/`); then the process (`service.py`), its side of the connection (`backend/core/daemon_serving.py`, with the same-user check in `backend/core/socket_peer.py`) and the client (`client.py`). No caller uses it yet.

**The process and the client:**
- One process per folder: it holds a file lock for its whole life, and a second one leaves before it loads a model. A client that finds one serving uses it, whoever started it.
- It leaves when idle, when told to, when its owner ends, and when the memory verdict reaches `memory_sovereign.judges.embedder.shed_at_tier` (HIGH). It finishes the batch in hand first and refuses the rest. A missing or stale verdict ends nothing. It is not started from that tier on either.
- The client starts it once for all its callers, on a thread of its own. A caller who runs out of time gets `Unavailable`; the start goes on for the next one. A request that met a process on its way out is asked once more, then given up.
- Started for another owner (O+V for the kernel), it goes through a short-lived helper, so ending O+V's children does not end it. `brainstem/parent_watch.py` took the helper's exit for the owner's; a changed parent now counts only when the declared parent was the direct one.
- Windows: `Unavailable`, as decided.
- Which folder and owner, the model's folder, admission and the observer's role: section 11. Still to come, with the voice move: the `speech_onset` pre-warm.

**Changed from the spec:**
- `batch_window_ms` is gone. What arrives while a slice runs makes up the next one, so waiting to fill a batch only adds delay.
- Two numbers are new. `terminate_over_ms`: a voice request lets a running slice finish unless that would take longer than this. `max_terminations`: work ended this often is let finish, so steady voice use cannot keep one long text from ever completing.
- The policy also gained `handshake_timeout_s`, `stop_grace_s`, `link` (reconnect and heartbeat) and `restart` (backoff and the crash-loop limit).

**Two more loaders** than section 3 lists: `backend/ml_memory_manager.py` and `backend/ml_model_loader.py`. The guard's list also holds two that are not runtime loaders (`install_rag_deps.py`, `scripts/prefetch_fastembed.py`) and the optional-import helper (`core/optional_dependencies.py`).

**Preemption, measured twice, not final.** The Mac was not quiet: a request alone took 13 ms at the median, against about 7 ms before. Voice p95 in ms, run 1 / run 2, with 16.5 for a request with no background work:

| Background work | Voice p95 | Work thrown away |
|---|---|---|
| 24-token slices, left to finish | 101.6 / 34.7 | 0% |
| 48-token slices, left to finish | 58.4 / 47.1 | 0% |
| 24-token slices, ended for voice | 66.3 / 19.1 | 27% / 14% |
| 32 texts at once, ended for voice | 36.4 / 44.2 | 80% / 90% |
| 32 texts at once, not ended | 489 / 541 | 0% |

Slices alone did not stay within 10 ms of quiet here. To be repeated on a quiet Mac before `terminate_over_ms` is settled. Memory did not grow over either run (316 to 268 MB, and 326 to 345 MB).

**Settled on a quiet Mac, 2027-01-01** (no tests running, load 2 to 4; operator's choice). `terminate_over_ms` went from 25 to 2 and `max_terminations` from 3 to 1000. The cause of the delay was the old limit of 3: a background text that voice had ended three times was then let finish, and voice waited for it. The slice size made no difference.

| | Before (25, 3) | Now (2, 1000) |
|---|---|---|
| Added to voice p95, requests without a pause (limit 10 ms) | 22.3 ms | 7.5 ms |
| The same, 4 ms between requests | 17.1 ms | 1.5 ms |
| The same, 100 ms between requests | none | none |
| Background texts per second, 4 ms between requests | 34.1 | 1.7 |
| Background texts per second, 100 ms between requests | 65.6 | 61.8 |

The price: while voice asks without a pause, background work nearly stops, and its callers run into `lanes.background.timeout_ms`. Cold start to the first vector in the same run: 326 ms at the median, 427 ms at p95 (8 starts).

**Vectors:** cosine 1.0 against fastembed on 30 texts, alone and in a batch. Text with half a surrogate pair made the tokenizer fail; it is now read as the replacement character.

**Cold start:** measured at a load of 47, so not final: 432 to 1,063 ms from process start to first vector with the model read from disk, 325 to 728 ms with it cached. A slow start can therefore pass the 400 ms voice limit; the caller then searches by words, as section 4.2 says. Through the whole client, on a busy Mac: 837 ms for the first vector.

**The connection's cost, not settled:** two runs on a busy Mac, one request at a time, median in ms: 23.1 in this process against 39.7 through the embedder, then 16.3 against 19.0. To be repeated on a quiet Mac before voice uses it. A cached text took 0.28 ms.

## 11. The one client of a process, 2026-12-31

`shared.client()` (`backend/core/embedder/shared.py`) is what every caller uses. Nobody does yet.

- **Cheap to ask for, also on an event loop.** Where the embedder is and which model it uses are looked up on the client's own thread, when one is started. Measured with the real model: 0.3 ms the first time, 0.002 ms after. If nobody in the process has read the policy file yet, the first call reads it (about 50 ms).
- **Whose it is** is asked at each start: folder `embedder/kernel`, owned by the kernel, while one runs; else `embedder/standalone`, owned by the process that starts it. An embedder O+V started before the kernel came up serves O+V until it is idle; for that time there can be two.
- **The model's files** come from fastembed's download cache, by the repository the policy names (`weights_repo`) and the revision the cache calls current (`weights.py`). Nothing is downloaded: with no files, callers search by words, and the message names the script that gets them.
- **Admission:** the memory verdict, everywhere. In the kernel, where the memory authority runs, `may_load` must agree too, at a cost of 372 MB (measured once, on a busy Mac). O+V has no authority, and `may_load` there would wait for one and then refuse.
- **`embed_named`** returns the vectors and the space they were made in. Vectors that are saved are labelled with that `digest`; asked for afterwards, the space could already be the next embedder's.
- A forked child makes a client of its own.

First vectors with the real model, process start included, on a busy Mac: 741 ms. That is past the 400 ms voice limit, so voice needs the pre-warm.

**Who moves what:** session C moves O+V's callers, `semantic_index.py` and `long_term_memory.py`. Voice memory and the spatial exemplars move before that, because `semantic_index.shared_embedder()` will then wait up to the background lane's 5 s.

## 12. Voice memory, spatial search and "will this take a while", 2026-12-31

`voice_memory.py`, `adaptive_exemplars.py`, `turn_kind.py` and `spatial/router.py` ask `shared.client()`; none of them uses `semantic_index` any more.

**Voice memory**
- A row is written with its words and gets its vector afterwards, `voice_memory.fill_rows` (8) at a time on the background lane. Nothing waits for the embedder inside a database write or on memory's one worker thread.
- A question waits `query_vector_timeout_s` (0.25 s) for its vector, then goes by words. A turn's whole time for memory is 0.4 s, the same as the interactive lane's limit, so that limit alone would have left the words no time.
- Rows are labelled with the space's digest. A row without a vector in the current space is found by its words, or by its time when the question names one, until it has one. Filling starts when a question meets such a row, and after any write. What the embedder cannot do now is done after a later use.
- Forgetting or replacing a fact gives every fact its vector first. While the question has a vector, a fact without one is not ended on a shared word.
- Fixed: an extraction that failed part way left the vectors in memory as `None`, and every later recall by meaning failed.

**Exemplars (spatial, turn kind)**
- They keep vectors and sources, never words. Those kept in another space are learned again from the turns themselves, where memory still vouches for them. Until that has worked, the kept file is not written over.
- With no embedder at boot, nothing is loaded and nothing is lost: warming is tried again when the user next speaks. Before, one failure ended the spatial router for the session.

**Start:** the daemon's `speech_start` starts the embedder. One that is already up is not kept up by it, so an embedder can still leave, idle, between the first sound and the question; that question goes by words.

**Measured** on a temporary copy of the operator's memory, busy Mac: 1,393 rows made again in 81 and 146 s beside constant questions (median 44 to 49 ms, slowest 304 ms); every old and new vector the same (cosine 1.0000); the first question with nothing running 302 to 307 ms, by words.

## 12. Out of boot, 2027-01-01

A boot started the embedder without needing a vector, and other things would have kept it up. From the times of the notes in two recorded runs (22:32 and 01:58), the notes of the screen alone would have held it for 83% and 67% of the run.

- **The space's name comes from the files.** The exemplar indexes and voice memory asked the embedder only which space its vectors are in. `shared.space_digest()` reads the two model files instead: about 50 ms, off the event loop, nothing started.
- **The last session's last turns** are learned with the next turn's trace, not by the boot. An index with nothing in it still learns at once.
- **Notes of the screen** (`ACTIVITY` rows) ask for no vector by themselves. They get one as the user begins to speak (`VoiceMemory.catch_up`), or with the next fact or turn. Until then they are found by their words.
- **It still starts at boot** when a declaration or the model has changed: that needs new vectors, once.

Measured with the real model and the real declarations, each boot a new process: started 0 times in a later boot (1 before). A question one second after the user began to speak was answered in 26 and 30 ms (33 before). Not yet seen in a live boot.
