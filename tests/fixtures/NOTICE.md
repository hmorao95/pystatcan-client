# Test fixtures

The JSON files in this folder are answers of the Statistics Canada Web Data
Service (WDS), recorded on 5 December 2026 and trimmed to keep them small:

- `cubes_list_lite.json`: five tables of `getAllCubesListLite`.
- `cube_metadata_18100004.json`, `cube_metadata_mixed.json`: the first four
  members of each dimension and the first two footnotes of table 18-10-0004-01
  (`getCubeMetadata`).
- `code_sets.json`: `getCodeSets` with the units of measure cut to the three
  used here and the survey, subject and classification lists cut to three rows.
- The other files are whole answers (data points of vectors 41690973,
  41690914 and 2062811, series information, the changed-table list of
  2026-11-16, the full-table URL, and error answers).

Tests change some values in memory (status and symbol codes, a revised value);
the files themselves are only trimmed.

Adapted from Statistics Canada, Web Data Service answers for tables
18-10-0004-01, 18-10-0006-01, 14-10-0287-01 and the table list, 5 December
2026. This does not constitute an endorsement by Statistics Canada of this
product. Used under the
[Statistics Canada Open Licence](https://www.statcan.gc.ca/en/terms-conditions/open-licence).
