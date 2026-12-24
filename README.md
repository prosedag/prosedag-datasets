# proseDAG datasets

Real documents for experiments with [proseDAG](https://github.com/prosedag/prosedag). Each set may be changed and passed on under its own licence.

The documents are plain. They have no proseDAG annotation, so that an experiment can start from the same text as a user does.

## Contents

[CATALOGUE.md](CATALOGUE.md) lists the sets with their licence, size and source.

| Path | What it holds |
|---|---|
| `data/<set>/docs/` | The documents |
| `data/<set>/licence/` | The licence or notice of the source. Keep it with every copy |
| `data/<set>/changes.jsonl` | Real changes that touched several documents or sections at once |
| `sources.json` | Where each set comes from, with the exact commit or date |
| `SHA256SUMS` | Checksums of everything in `data/` |

Files from Git repositories are copied byte for byte. Regulations are converted from the XML of [eCFR](https://www.ecfr.gov/). `licence/NOTICE.md` in each of those sets says what the conversion leaves out.

## Real changes

A line of `changes.jsonl` is one commit, or one day on which regulations were amended. It names the documents or sections that changed together. This can become the answer key of an experiment, because it does not come from a graph.

**Nobody has read these changes yet.** Changed together does not mean that one depends on the other: a new feature may be described in two places, and one day can hold two rules. Read them, and keep only those that fit your question. Sets without the file had no such change.

To get the documents as they were before a change:

```bash
# a commit: the version before it is its parent
git -C .cache/git/laravel__docs rev-parse <commit>^
python tools/build.py laravel-docs --version <parent commit> --out /tmp/before

# a regulation: use the date in "version_before"
python tools/build.py hipaa-fda --version 2024-06-24 --out /tmp/before
```

## Rules for experiments

- Annotate a copy outside `data/`, made from the version before the change.
- Whoever annotates must not see the change or `changes.jsonl`.
- A model may know public texts. Prefer changes that are newer than its training data, and report the dates.
- Name the set and its commit or date in the results.

## Build it again

```bash
sha256sum -c --quiet SHA256SUMS         # check the files
python tools/build.py                   # fetch and build every set
python tools/find_changes.py            # list the changes; slow for the regulations
```

Python 3.10 or later and git are enough. Downloads stay in `.cache/`, which can be deleted.

## Licence

The scripts are under the [MIT License](LICENSE). It does not cover `data/`: each set there keeps the licence of its source.

The Rust RFC repository says that its change to MIT or Apache-2.0 is still in progress. The nine RFCs here all started in 2018 or later, after the licence files were added in 2017.
