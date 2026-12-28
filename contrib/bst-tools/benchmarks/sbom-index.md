# Saved inventory search measurements

Run from the repository root with `bst-tools` installed.

```sh
python3 contrib/bst-tools/benchmarks/sbom_index.py --files 250 --repeats 3
```

Each row below is a median across three fresh Python processes on Linux
x86-64, AMD EPYC 9V74 and CPython 3.12.16. The fixture generator makes
native v1 reports without ELF or link evidence. Tiny images have one
file each. Shared images use the same 250-file report under distinct
labels. Disjoint images have distinct file contents at the same 250
paths. A provider query matches one file in the first image, and in
all images for the shared case. The driver compares complete result
digests across all phases and repetitions.

Direct uses the original saved-report search. Cold starts with no
database. Warm uses a populated database from the preceding cold process.
The OS file cache is uncontrolled. These are local measurements. Total
time includes opening and committing the index, with interpreter startup,
fixture generation and formatting of results excluded. Read time covers
input reads, digest checks, validation, insertion and file selection as
applicable. First measures time through the first matching image inside
the search engine. The CLI emits a complete document after the query.
RSS is the process peak including Python. Rows counts file postings
handed to search. Expanded bytes were zero in every case because the
input was saved JSON. Index size is measured after closing SQLite.

| Set | Images | Mode | Total ms | Read ms | First ms | Peak MiB | Rows | Index bytes |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| tiny | 1 | direct | 0.34 | 0.26 | 0.33 | 16.00 | 1 | 0 |
| tiny | 1 | cold | 1.33 | 0.35 | 1.08 | 16.75 | 1 | 32768 |
| tiny | 1 | warm | 0.92 | 0.45 | 0.77 | 16.75 | 1 | 32768 |
| tiny | 10 | direct | 1.06 | 0.92 | 0.33 | 16.00 | 10 | 0 |
| tiny | 10 | cold | 2.57 | 1.31 | 1.06 | 16.75 | 1 | 32768 |
| tiny | 10 | warm | 1.48 | 0.92 | 0.86 | 16.75 | 1 | 32768 |
| tiny | 100 | direct | 4.88 | 4.27 | 0.36 | 16.00 | 100 | 0 |
| tiny | 100 | cold | 10.17 | 8.34 | 1.10 | 16.88 | 1 | 98304 |
| tiny | 100 | warm | 4.19 | 3.08 | 0.83 | 16.88 | 1 | 98304 |
| shared | 1 | direct | 4.66 | 4.05 | 4.65 | 16.12 | 250 | 0 |
| shared | 1 | cold | 6.67 | 5.36 | 6.34 | 16.88 | 1 | 86016 |
| shared | 1 | warm | 1.19 | 0.57 | 1.03 | 16.75 | 1 | 86016 |
| shared | 10 | direct | 38.58 | 36.45 | 4.00 | 16.38 | 2500 | 0 |
| shared | 10 | cold | 6.31 | 5.08 | 5.32 | 16.88 | 10 | 86016 |
| shared | 10 | warm | 1.73 | 1.12 | 0.78 | 16.75 | 10 | 86016 |
| shared | 100 | direct | 361.14 | 337.92 | 3.85 | 16.88 | 25000 | 0 |
| shared | 100 | cold | 15.37 | 13.18 | 6.20 | 17.00 | 100 | 86016 |
| shared | 100 | warm | 9.23 | 7.76 | 0.76 | 17.00 | 100 | 86016 |
| disjoint | 1 | direct | 4.09 | 3.79 | 4.07 | 16.12 | 250 | 0 |
| disjoint | 1 | cold | 5.86 | 4.67 | 5.50 | 16.88 | 1 | 86016 |
| disjoint | 1 | warm | 1.06 | 0.44 | 0.91 | 16.75 | 1 | 86016 |
| disjoint | 10 | direct | 43.16 | 40.17 | 4.79 | 16.38 | 2500 | 0 |
| disjoint | 10 | cold | 48.76 | 47.24 | 5.43 | 17.62 | 1 | 552960 |
| disjoint | 10 | warm | 2.38 | 1.49 | 0.93 | 16.88 | 1 | 552960 |
| disjoint | 100 | direct | 403.76 | 378.24 | 4.34 | 16.75 | 25000 | 0 |
| disjoint | 100 | cold | 530.04 | 523.78 | 5.72 | 19.75 | 1 | 5406720 |
| disjoint | 100 | warm | 17.20 | 15.55 | 0.96 | 19.00 | 1 | 5406720 |

At 100 disjoint images the first indexed query costs about 126 ms more
than direct search. One more query on the same data recovers that cost in
this fixture. Shared reports benefit during the first run as well. For
occasional small searches direct mode keeps startup overhead low. These
numbers do not measure rich loader graphs, source tar scans or network I/O.
