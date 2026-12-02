"""Plan compared with what happened: `factory conform` (C1).

Compares the expected agent calls (expected.jsonl) with the calls in the trace and lists
rule departures. Gives exact integer counts. Exit 0 when everything matches and every
departure is explained, 1 otherwise. Python 3.9 standard library only.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import factorylib as lib  # noqa: E402

DONE = ("done", "ok", "approved", "passed", "complete", "completed", "success")


def _read_jsonl(path):
    rows = []
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return rows
    for raw in text.splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _norm_call(value):
    """The driver names builder calls <piece>.builder.<n>; the plan calls that role maker."""
    return lib.norm_call(value)


def _call_id(row):
    value = row.get("call")
    return _norm_call(value) if isinstance(value, str) and value else None


def kit_summary_call(row):
    """True for the kit's own helper calls (the summary writer): never planned, never a gap.
    The same rule as factory check (factorylib.kit_helper_call)."""
    return lib.kit_helper_call(row)


def compare(expected_rows, trace_rows):
    expected = []
    for row in expected_rows:
        cid = _call_id(row)
        if cid and cid not in [e[0] for e in expected]:
            expected.append((cid, row))
    expected_ids = set(e[0] for e in expected)

    spans = {}
    order = []
    for row in trace_rows:
        if row.get("kind") != "agent_call":
            continue
        key = row.get("span_id") or ("line%d" % len(order))
        if key not in spans:
            spans[key] = dict(row)
            order.append(key)
        else:
            spans[key].update({k: v for k, v in row.items() if v is not None})
    logged = [spans[k] for k in order if _call_id(spans[k]) and not kit_summary_call(spans[k])]

    seen = {}
    for call in logged:
        seen.setdefault(_call_id(call), []).append(call)

    matched = [cid for cid, _ in expected if cid in seen]
    missing = []
    for cid, row in expected:
        if cid not in seen:
            missing.append("%s: %s call for piece %s was planned but is not in the record" % (
                cid, row.get("role") or "agent", row.get("node") or row.get("piece") or "?"))
    unplanned = ["%s: %s call for piece %s is in the record but was not planned" % (
        cid, calls[0].get("actor") or "agent", calls[0].get("node") or "?")
        for cid, calls in seen.items() if cid not in expected_ids]
    duplicate = [cid for cid, calls in seen.items() if cid in expected_ids and len(calls) > 1]
    unfinished = [cid for cid, calls in seen.items() if cid in expected_ids
                  and not any(str(c.get("status") or "").split(" ")[0].lower() in DONE and c.get("end")
                              for c in calls)]
    counts = {
        "expected": len(expected),
        "logged": len(logged),
        "matched": len(matched),
        "missing": len(missing),
        "unplanned": len(unplanned),
        "duplicate": len(duplicate),
        "unfinished": len(unfinished),
    }
    return counts, missing, unplanned, duplicate, unfinished


def main(argv):
    argv = list(argv)
    want_json = "--json" in argv
    rest = [a for a in argv if a != "--json"]
    build = rest[rest.index("--build") + 1] if "--build" in rest and rest.index("--build") + 1 < len(rest) else None
    try:
        chosen = lib.select_build(build)
    except lib.FactoryError as exc:
        sys.stderr.write(exc.line() + "\n")
        return exc.code
    bdir = Path(chosen.dir)
    expected_rows = _read_jsonl(bdir / "expected.jsonl")
    trace_rows = _read_jsonl(bdir / "trace.jsonl")
    counts, missing, unplanned, duplicate, unfinished = compare(expected_rows, trace_rows)
    dep = lib.departures(bdir)
    deviations = {
        "total": int(dep["total"]),
        "unexplained": int(dep["unexplained"]),
        "items": [lib.departure_text(item) for item in dep["items"]],
        "unexplained_items": [lib.departure_text(item) for item in dep["unexplained_items"]],
    }
    proof = __import__("proof")
    contract_counts = proof.record_counts([r for r in trace_rows if isinstance(r, dict)], proof.plan_goal_map(bdir))
    unproven = list((contract_counts or {}).get("merged_without_proof") or [])
    lockmod = __import__("lock")
    locked = [lockmod.problem_text(item) for item in lockmod.hand_problems(bdir)]
    ok = not (missing or unplanned or duplicate or unfinished or deviations["unexplained"] or unproven
              or locked)
    result = {
        "build": "%s/%s" % (chosen.project, chosen.id),
        "ok": ok,
        "counts": counts,
        "missing": missing,
        "unplanned": unplanned,
        "duplicate": duplicate,
        "unfinished": unfinished,
        "deviations": deviations,
        "contracts": contract_counts,
        "locked_tests_changed": locked,
    }
    if want_json:
        sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    else:
        out = ["Plan compared with the record for %s: %s" % (result["build"], "conforms" if ok else "does not conform")]
        out.append("  " + ", ".join("%s %d" % (k, v) for k, v in counts.items()))
        out.append("  " + lib.CALL_COUNT_NOTE)
        for title, items in (("missing", missing), ("unplanned", unplanned),
                             ("duplicate", duplicate), ("unfinished", unfinished)):
            for item in items:
                out.append("  %s: %s" % (title, item))
        if contract_counts:
            out.append("  " + proof.counts_text(contract_counts))
            for item in unproven:
                out.append("  merged without proof: %s" % item)
        for item in locked:
            out.append("  locked test changed: %s" % item)
        out.append("  rule departures: %d (%d unexplained)" % (deviations["total"], deviations["unexplained"]))
        for item in deviations["items"]:
            out.append("    " + item)
        sys.stdout.write("\n".join(out) + "\n")
    return lib.EXIT.OK if ok else lib.EXIT.NO


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
