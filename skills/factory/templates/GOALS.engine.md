# GOALS (engine format): <build id>

Use this file with `templates/GRAPH.engine.yaml`. The older template, `GOALS.md`, stays for the hand-run process.

Each criterion is one row of the table below, with an id that looks like `G<number>.<number>` (for example `G1.1`). The same ids go in the `criteria` list of exactly one piece in the graph. Write the plain words so that someone who was not in the room could check them.

## Criteria

| Id | In plain words | Proof |
|---|---|---|
| G1.1 | A person can press Export and get a CSV file with one row per list item. | `tests/test_export.py`, test for one row per item |
| G1.2 | An empty list gives a file with only the header row. | `tests/test_export.py`, test for the empty list |
| G2.1 | The page shows the Export button and a message when the file is ready. | `tests/test_page.py`, test for the button and the message |
