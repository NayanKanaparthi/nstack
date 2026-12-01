# GOALS (engine format): <build id>

Use this file with `templates/GRAPH.engine.yaml`. The older template, `GOALS.md`, stays for the hand-run process.

Each criterion is one row of the table below, with an id that looks like `G<number>.<number>` (for example `G1.1`). The same ids go in the `criteria` list of exactly one piece in the graph. Write the plain words so that someone who was not in the room could check them.

Each criterion also needs one contract in `CONTRACTS.json` next to this file (start from `templates/CONTRACTS.json`): it says how Factory checks the goal for real. A piece is approved only when the locked check of every goal it owns passed or the owner waived the goal.

In the Proof column, name the file and the function the test should use, for example `src/export.py`, function `export_rows`. The test writer writes its tests against those names, so the builder and the tests agree on where the code lives.

## Criteria

| Id | In plain words | Proof |
|---|---|---|
| G1.1 | A person can press Export and get a spreadsheet file with one row per list item. | `tests/test_export.py`, test for one row per item, calling `export_rows` from `src/export.py` |
| G1.2 | An empty list gives a file with only the header row. | `tests/test_export.py`, test for the empty list, calling `export_rows` from `src/export.py` |
| G2.1 | The page shows the Export button and a message when the file is ready. | `tests/test_page.py`, test for the button and the message, using `render_page` from `src/page.py` |
