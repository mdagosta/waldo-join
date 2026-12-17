# Parked: split code/stack-v2-edu into a manifest per shard

Parked 2026-12-07; not started. Rung 0 goes ahead without it (see "Without the split" below).

## Why

`code/stack-v2-edu` is one manifest of 246 shards, 67.8 GB. waldo pins and fetches every shard of
a manifest it's given (`corpus/bom.go` BuildBOM, `corpus/materialize.go`); record filters apply
only after the download. So nothing smaller than all of it can be named.

## The idea

Language directories, one manifest per shard:

```
code/stack-v2-edu/
  index.yaml              # entries: c, cpp, go, ..., python, rust, typescript (type dir)
  python/
    index.yaml
    stack-v2-edu-python-0001.yaml ... -0036.yaml
  rust/
    stack-v2-edu-rust-0001.yaml ... -0003.yaml
  ...
```

`code/stack-v2-edu` still means all of it (WalkCorpora walks nested directories, as
`code/permissive/linux-core` does), `code/stack-v2-edu/python` means all Python, and one file
means one shard of about 275 MB. Saved BOMs don't change: they pin shards and never revisit the
index.

## What the index checker needs of each manifest (index/verify.go)

- `name` equal to its filename.
- `licenses` the sorted union of its shards' licenses; `content.programming_languages` its one
  language.
- Manifest-level content assessment and redaction totals equal to the sum over its shards (every
  shard carries its own, so they compute exactly).
- The rest of the header (sources, converted_by, record_kind) copied as it is.

A script of about 100 lines, run from a Makefile target, then `waldo index verify`. Language per
shard comes from `plans/stack-v2-edu-shards-by-language.tsv`; it has no upstream file number, so
shards are numbered in manifest order.

## Before doing it

- The index is gmk's: only he has committed under `code/stack-v2-edu`, and this checkout has no
  remote. Changing its layout upstream is his call. A re-ingest would rebuild the single manifest
  unless `waldo index ingest` learns to split by input file.
- Until then, the same script can write the split into a local index (like the soak's
  `index-local`).
- It doesn't replace join's change: today every unit gets the stage's whole corpus list, so
  every identity still downloads every listed shard. Small manifests make "a unit names its own
  corpora" clean.

## Without the split

Download all 67.8 GB once into one lookaside cache that every identity shares. See
plans/ladder.md, open question 3.
