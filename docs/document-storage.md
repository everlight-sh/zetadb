# Native document storage

The database implementation lives in `src/document/`. Its files are independent
of the historical KV format. All integers below are little endian. References
are checked integers into tables; serialized files contain no process pointers.

## File and frame envelope

`documents.axdb` starts with a 40-byte header:

| Bytes | Meaning |
|---:|---|
| 0–7 | `AXDOC001` |
| 8–15 | Version 1 or 2, u64 |
| 16–31 | File origin bytes |
| 32–39 | FNV-1a-64 over the preceding 32 bytes |

Each frame has a 32-byte header, a bounded body, and a 16-byte footer. The header
contains an eight-byte tag, body length (u64), revision (i64), and checksum (u64).
The footer contains total frame size (u64) and `AXDONE01`. The checksum covers
the first 24 header bytes followed by the body. Versions 003 and later use
MurmurHash64A, seed zero; older versions use FNV-1a-64. These detect accidental
corruption and are not cryptographic authentication.

Ordinary journal frames use `AXDTB003`. A commit that only inserts and
replaces documents, with the catalog unchanged and no index entries before or
after it, uses `AXDTB005` (a put frame). Its body is history floor (u64), event
count (u64), one packed null byte (the image before every insert), a name count
(u8) and each collection name as a length byte and its bytes. Each event follows
as one u64 word (name index in bits 0–7, operation in bits 8–15: 1 insert or
2 replace, key length in bits 16–31, value length in bits 32–63), the key and
the packed document. Order supplies the event ordinals. The writer uses a put
frame only when the image before every replacement is already in the file, so
the frame never repeats it: recovery takes the catalog, the empty index state
and each replaced document's previous image from the previous revision. A put
frame is invalid if a name is not a distinct collection of the catalog, an
insert names a live key, a replacement names a missing key, a key appears twice,
or the previous revision has index entries.

A commit that only changes documents, but with index entries before or after it
or with deletes among its changes, uses `AXDTB006`. Its body is that of
`AXDTB005`, plus operation 3: a delete, with a value length of zero and no value
bytes. The shared null byte is its image after. The frame holds no index
entries. Recovery derives them from the changed documents, and a frame whose
documents break an index rule is invalid. A small commit is therefore small in
the file however large its indexes are; before `AXDTB006` it repeated every
entry. Catalog changes still use `AXDTB003`, which writes the entries.
Recovery applies a run of put frames, and of the `AXDTB004` frames between them,
to one table and brings the read cache and the indexes up to date once, at the
end of the run. A commit does the same for its own changed rows.

A delete-only commit in a database with index entries uses `AXDTB004`. Its body is history floor (u64),
delete count (u64), one packed null byte, then each deleted identity as two
u64 lengths followed by collection and key bytes. Order supplies the event
ordinals. Recovery inherits the catalog, restores change-feed before images
from the previous records, and removes those identities from the index state.
The packed null byte supplies the shared change-feed after image.
Delete-only commits leave the table of rows as it is. A bitmap marks the
removed row positions, and they leave the indexes and the lists of rows of their
collections at once. The marked rows are dropped by the next general commit or
checkpoint, by a save once they are an eighth of the table, and at the memory
limit before deciding whether a commit fits.
Current readers accept all four formats. A reader that predates `AXDTB004`,
`AXDTB005` or `AXDTB006` cannot open a journal containing one of those frames.

A full typed snapshot uses `AXDSB003`;
compact snapshots use `AXDSB004`. Readers also accept the original JSON
`AXDTX001` / `AXDSNP01`, binary JSON `AXDTB001` / `AXDSB001`, and initial typed
`AXDTB002` / `AXDSB002` envelopes. Logical backups currently use `AXDSB003`.
A checkpoint is recognized only as the first frame after the envelope: byte 40
in version 1, byte 128 in version 2.
Subsequent journal revisions must increase by one, and each journal's events
must have sequential ordinals and a final end-of-commit marker.

## Reserved journal envelope (version 2)

New files initially contain 256 KiB, with the first journal frame at byte 128.
This reserves file length; it does not promise physically allocated disk blocks.
Version 1 readers/writers continue to use the exact byte-stream layout above.

Two 40-byte commit markers start at offsets 40 and 80. Each is `AXDRT001`,
logical end (u64), revision (i64), generation (i64), and FNV-1a-64 over the
preceding 32 marker bytes. Generation equals revision. Fresh files contain two
identical revision-zero markers with logical end 128. The rest is initially zero.

A commit writes the complete existing journal frame and a 32-byte zero sentinel,
then replaces the alternate marker and synchronizes file data plus all metadata
needed to retrieve it. File capacity grows in 128 KiB chunks, written when they
are added, so a later commit overwrites blocks the file already has. A
reference or lazy checkpoint, once synchronized, shortens the file to its new
logical end plus the 32-byte sentinel, rounded up to 4 KiB; a crash before the
shorter length is durable leaves the longer file, which is equally valid. Linux
uses kernel `fdatasync`; Darwin retains the full hardware-cache barrier. Creating
or replacing a directory entry still requires a separate directory `fsync`.

The latest valid marker determines the trusted prefix. Its exact boundary and
revision must match full frame decoding; incomplete or corrupt acknowledged
frames are errors, and recovery never truncates that prefix as an uncommitted
tail. With one invalid marker, recovery validates any remaining complete suffix,
rejects malformed nonzero suffix data, and repairs both markers before returning.
Both invalid markers fail recovery. A complete but unpublished transaction has
an uncertain outcome; healthy markers permit discarding it, while damaged-marker
recovery may retain its complete validated frame. No partial batch is published.

Commits and checkpoints check physical capacity and current marker end, revision
and generation. A retained older database handle therefore cannot overwrite a
newer commit merely because both commits fit the same physical file length.

A `checkpoint` on a reserved (version 2) file whose bytes are mostly live
writes a reference checkpoint (below). Otherwise, and always for an explicit
`compact`, the full rewrite emits version 1 compact storage for old-reader
interoperability. Later appends to that file use the legacy byte stream.
`{"op":"compact","reserve":true}` rewrites into a reserved file instead: the
version 2 envelope, a compact snapshot at byte 128 and a fresh reserve. Every
reader of version 2 accepts it, and the commits that follow stay fast. The
embedded library (`src/lib.neo`) does this by itself once the journal is eight
times the size it had after the last rewrite, and at least 16 MiB. A backup is
the same version 1 file that `compact` writes.

## Reference checkpoints (`AXDSH005` + `AXDSR005`, version 2 only)

Every record and retained event in memory knows the absolute file offsets of
its key and typed value bytes (`key_at`/`at`, `key_at`/`before_at`/`after_at`).
Commits compute them from the journal body they write; decoders, journal replay
and full rewrites set them for the bytes they read or place. A reference
checkpoint stores only offsets to those bytes, so it neither copies nor
re-encodes documents. It is chosen when the reserved journal end is at most
4 × the live estimate + 4 MiB and every offset is known; otherwise the full
rewrite compacts the file.

One gathered write appends two frames at the logical end, using the ordinary
frame envelope with the current revision (not revision+1) and MurmurHash64A:

- `AXDSH005` body: event count u64, then 64-byte events — sequence i64,
  ordinal i64, flags u32 (operation | end<<3), name u32, key offset u64, key
  length u32, before length u32, before offset u64, after offset u64, after
  length u32, zero u32.
- `AXDSR005` body: floor i64, catalog blob, index-entry blob; record count u64
  then 32-byte records — name u32, key length u32, key offset u64, value length
  u32, zero u32, value offset u64; name count u64 and name blobs; per name its
  record count u64 and total value bytes u64; finally the `AXDSH005` frame
  offset u64, its total size u64 and the event count u64.

Names are indices into the `AXDSR005` name table. Every referenced span must lie
at or after byte 128 and before the frame that references it; the history frame
must immediately precede the reference frame.

Publication writes the frames and a zero sentinel, then a commit marker with the
same revision and generation but the longer logical end into the alternate root
slot, then the reference frame offset as an 8-byte hint at offset 120, and
synchronizes once. Root selection prefers the higher generation and, for equal
generations, the longer end, so a torn checkpoint marker leaves the previous
marker valid; damaged-marker salvage verifies and skips the checkpoint frames.

The hint is never trusted. Recovery uses it only if it names a complete,
checksummed `AXDSR005` frame inside the published end with a revision no greater
than the root's; it then verifies every earlier frame's checksum, validates
every referenced identity and typed value, and replays later journal frames.
Any doubt falls back to replaying the whole journal, which verifies and skips
`AXDSH005`/`AXDSR005` frames. A corrupt published reference frame fails
recovery like any other acknowledged frame.

### Lazy open

For a large reserved journal with small maintained views, the checkpoint
can write a single `AXDSH005` frame. Its body contains the `AXDLZ006` marker,
a length-prefixed JSON object of source collection counts and packed sizes,
and a typed snapshot with the catalog and maintained records. This payload is
limited to 4,096 maintained records and 1 MiB. A negative signed offset in the
checkpoint hint identifies this frame. Older readers skip it during journal
replay, as they do the ordinary history frame.

`document_open_lazy` (used by the command-line executable) loads the latest
checkpoint when it is the last published frame. For a complete reference
checkpoint it verifies the frames that contain computed collections and decodes
their rows. For a lazy checkpoint it verifies the frame and decodes its inline
maintained rows. It records other collections in `DocumentState.absent` with
their record counts and packed sizes. Aggregates that
are fully answered by loaded rows (computed collections, or a source aggregate
served by its matching maintained view after the usual row/memory guards from
the stored statistics) run directly. Any path that would read absent rows
returns internal status -7; `document_session_command` then loads the complete
state and runs the command again. With a lazy checkpoint, complete recovery
verifies and replays the journal to load ordinary rows, indexes, and history.
Current point reads can verify a bounded journal prefix once and find the
newest matching value directly in the packed frames. This path decodes only
that value and serves up to four point reads before loading the primary index
for longer command streams. Requests using snapshots or transactions,
unsupported frames, and prefixes exceeding the read budget use full recovery.
Commands that read only maintained aggregates can defer detection of damage
in source frames until the first command that needs those frames.
The HTTP server, restore and verification use the complete `document_open`.

## Compact snapshot body (`AXDSB004`)

A blob consists of its byte length (u64), followed by that many bytes. A table
starts with its element count (u64). The body contains, in order:

1. History floor (i64).
2. Catalog blob containing a JSON object.
3. Index-entry blob containing a JSON array.
4. String table: a count followed by UTF-8 blobs.
5. Document-value table: a count followed by validated typed-value blobs.
6. Record table: a count followed by fixed 12-byte entries.
7. Event table: a count followed by fixed 36-byte entries.

Each record is `[collection string ID:u32, key string ID:u32, value ID:u32]`.
Collection names must be nonempty and at most 255 bytes; record keys must be
nonempty and at most 4,032 bytes. Record values must be objects and collections
must exist in the catalog. Duplicate record identities fail recovery.

Each event contains:

| Offset | Field |
|---:|---|
| 0 | Revision, i64 |
| 8 | Ordinal, i64 |
| 16 | Flags, u32 |
| 20 | Collection string ID, u32 |
| 24 | Key string ID, u32 |
| 28 | Before value ID, u32 |
| 32 | After value ID, u32 |

The low three flag bits are operation 1 (insert), 2 (replace), 3 (delete),
4 (reset), or 5 (drop); bit 3 is end-of-commit. Other flag encodings are invalid.
Insert/replace/delete events require nonempty keys and the corresponding
null/object before/after shape. Reset/drop events have empty keys and null
images. Event revisions must be positive and no greater than the snapshot
revision, and ordinals must be nonnegative.

The current writer interns strings and typed values in first-use order: current
records first, then retained events. Shared document images are encoded once.
This is an encoder policy; readers validate each referenced table independently
and do not require table entries to be unique. Counts are bounded by the
remaining body before allocation. Every reference is checked before indexing.
The decoder also validates UTF-8 and every typed span, and rejects trailing body
bytes. Original value bytes are retained as immutable slices.

A checked object-key layout from the first value can be reused for objects with
up to 64 fields. Both the complete key-offset table and key bytes must match.
Every candidate still checks all value offsets, tags, UTF-8 payloads, nested
values and depth; a mismatched layout uses full validation. The recovery cache
does not change the file format or trust a stored validation flag.

Checkpoint interning uses pre-sized numeric lookup tables. Value lookups try a
fast word hash for at most 16 probes, then fall back to SipHash in the same
table. Content equality determines reuse, so collisions do not change first-use
indices. Forced-collision tests check 700 distinct values and repeated duplicates
against an independent encoder. Frame checksums and publication ordering are
unchanged.

## Publication and recovery

Successful durable commits write the complete frame and fully sync before
publishing a new in-memory snapshot. Multipart writes preserve cumulative
short-write errors. Write/sync failures poison the handle. Full-rewrite
checkpoints write and sync a temporary file, rename it over the old generation,
then sync the directory. Reference checkpoints append and sync once (above). No
sync is omitted by either encoding.

In version 1, an incomplete trailing journal frame is truncated to the last
complete frame, unless the file still ends with a finished frame: then a stored
length is damaged and the file is refused.
A version 2 commit writes its frame and its marker with one sync, so a power
loss can keep the marker without all of the frame. Reopening takes such a commit
back to the marker before it, when a 512-byte sector of the frame is still all
zeros, or when the marker names an end past a file whose size is a multiple of
4 KiB, as every size the file grows to or is trimmed to is. Any other damage to
an acknowledged frame, and any other shorter file, is refused.
A complete frame with a bad checksum or malformed structure fails recovery.
An interrupted restore remains protected by an incomplete marker. Old readers
cannot read new snapshot tags, so rollback requires a retained pre-upgrade backup.

Independent byte encoders and malformed-frame tests are in
`tests/documents_binary.py`, `tests/documents_packed.py`, and
`tests/documents_compact.py`. The first checks the exact `AXDTB004`,
`AXDTB005` and `AXDTB006` bytes, their before images, torn tails and checksummed invalid
bodies. `tests/documents_compact.py` checks the complete compact byte layout,
all table references and model results, mixed-format restart, empty/dropped
collections, and checksummed malformed bodies.
`tests/documents_offsets.py` checks that every recorded key/value offset names
its exact file bytes after commits, deletes, derived rows, rewrites and reopen.
`tests/documents_reference.py` decodes `AXDSH005`/`AXDSR005` independently
against queried state and history, compares lazy, complete, hint-fallback and
torn-root recovery with a compacted twin, and checks damaged frames and values.

## Current performance status

The figures of the latest run are in the README and in
`bench/common/results/2026-12-22/`. The file on disk is as large as SQLite's at
10,000 documents. Most of it is the documents: a packed document repeats its
field names and an offset table per field (about 130 bytes for the benchmark's
five-field document).

### Checked scalar ingestion

Small flat documents and integer computed fields share a checked scalar staging
path. Each input member is decoded once, duplicate names are rejected before
computed expressions run, and one final typed object buffer preserves the
existing key order and integer/boolean/text representation. Unsupported nested,
floating or wide inputs use the general validator and encoder. Original numeric,
depth, size and duplicate-key error precedence remains covered by differential
and independent-model tests. This changes no file format or durability boundary.

### Matching maintained groups in queries

A query beginning with an exact maintained one-stage group can read that view
when its next stage supplies a complete integer direction sort on `_id`. Group
identities must be unique integers or null, which removes stable-sort tie/order
ambiguity. The original source row and memory guards still run. Catalog planning
is bounded to 64 collections; mismatched definitions, unsupported identities,
sorts and larger catalogs retain full grouping. Later pipeline stages still run
normally. Immutable snapshots use their own catalog and maintained records.

### Shared history construction and bounded read fragments

Prefix-preserving commits allocate retained history and the new events together.
The existing journal encoder takes a checked span of that history, preserving
identical on-disk bytes without another full event array. Non-prefix changes keep
the general diff path. New-event ordinals start at zero independently of the
retained prefix, and only the final new event closes its commit.

Optional encoded JSON fragments cover at most 64 collection names and, for each
small range, at most 64 rows / 8 KiB of typed documents. Cache hits compare all
current typed bytes. Detached validation copies avoid keeping replaced value
buffers alive. Memory estimates include names, validation bytes and fragments;
commit/recovery drops optional fragments before rejecting a tight logical budget.
Immutable snapshots retain their own values and cache state.

## Indexes in memory

An index is a table from a 64-bit hash of a value to the numbers of the rows whose
documents have it, in row order (`src/document/index.neo`). It holds neither the
values nor the keys: whoever takes rows from it compares the documents, so two
values with one hash cost a comparison and not a wrong answer. A unique index of
several fields has a second table for whole tuples. The tables are made from the
documents when the database is opened. The JSON entries that `AXDTB003` frames,
checkpoints and backups hold are written for readers of earlier releases; they
are not used here.

## Documents read from the file

Opening a file of 1 MiB or more maps it (`std:mapped`) instead of reading it. The
frames are checked as before, and the keys and packed documents of rows and events
are slices of the mapping: the system reads their pages when they are used and may
drop them again. New documents are in memory at first. Once the journal has grown
by 8 MiB, or by 32 bytes for each row if that is more, that part of the file is
mapped and every value that is stored in it, and has the same bytes there, is
swapped for the mapping's. A mapping goes away with its last slice.

This relies on journal bytes never changing once they are written: commits only
append, recovery clears only what follows the last valid frame, and compaction
writes another file and renames it. An open snapshot keeps the old file's mapping,
and so its disk space, until it is released. Truncating the file from outside, or a
disk that cannot read a page, ends the process, where reading would return an error.

Compaction and backups write through a 256 KiB buffer; the size and the offsets are
known from the tables before. In memory they need the tables of distinct keys and
values, not the values.

## One document written in place

A command that inserts, replaces or upserts one document in a collection of
more than 64, with nothing derived from that collection, does not go through the
general commit. Its frame is built from the current state, written and synced,
and then the state is changed in place, the indexes with it, so the time does not
grow with the number of documents. Deletes are published in the same way. The frame is the one the
general commit writes; `tests/documents_put_one.py` compares both, byte for
byte.
