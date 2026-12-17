#!/usr/bin/env python3
"""Counts each repo's kept tokens in code/permissive's shards, for `rung0.py --mixed` to deal by.

  repo_tokens.py <out.json> <shard.parquet> ...

Kept is rung 0's filter: files with one of rung0.py's extensions. The count is each record's
token_count (cl100k, as the shards carry it), summed by its source_name. Needs pyarrow.
"""
import collections
import json
import os
import sys

import pyarrow.parquet as parquet

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rung0 import EXTENSIONS  # noqa: E402


def main():
    out, shards = sys.argv[1], sys.argv[2:]
    tokens = collections.Counter()
    for path in shards:
        shard = parquet.ParquetFile(path)
        for group in range(shard.num_row_groups):
            rows = shard.read_row_group(group, columns=["meta", "source_name", "token_count"]).to_pydict()
            for meta, source, count in zip(rows["meta"], rows["source_name"], rows["token_count"]):
                if os.path.splitext(json.loads(meta).get("source_path", "") if meta else "")[1] in EXTENSIONS:
                    tokens[source] += count or 0
    counted = {"from": f"repo_tokens.py on code/permissive's {len(shards)} shards: each repo's kept tokens, cl100k",
               "tokens": dict(sorted(tokens.items(), key=lambda item: item[0].lower()))}
    with open(out, "w") as file:
        file.write(json.dumps(counted, indent=1) + "\n")


if __name__ == "__main__":
    main()
