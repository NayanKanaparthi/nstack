"""Loop facts: `factory loop` (V1).

One flat row per round of every piece: which criteria passed or failed, what was sent
back, why the loop ended, and which other pieces ran side by side with that round.
Reads the append-only trace of the selected build. Python 3.9 standard library only.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import factorylib as lib  # noqa: E402

INF = float("inf")


def _text_list(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item if isinstance(item, str) else json.dumps(item, sort_keys=True) for item in value]
    return []


def _round_of(line):
    value = line.get("round")
    return line.get("iteration") if value is None else value


def _read(path):
    lines = []
    with open(str(path), encoding="utf-8", errors="replace") as stream:
        for raw in stream:
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict):
                lines.append(line)
    return lines


def collect(lines):
    """Flat rows, one per (piece, round), sorted by piece then round."""
    spans = {}      # span_id -> merged record
    rounds = {}     # (piece, round) -> dict of facts
    order = []

    def row(piece, number):
        key = (piece, number)
        if key not in rounds:
            rounds[key] = {"piece": piece, "round": number, "passed": [], "failed": [],
                           "sent_back": [], "ended_because": None, "verdict": None,
                           "starts": [], "ends": [], "open": False, "stopped": None}
            order.append(key)
        return rounds[key]

    loose = []      # loop_stop lines with no usable round: (piece, reason)
    for line in lines:
        span = line.get("span_id")
        if span is not None and line.get("kind") == "agent_call" and span not in spans:
            spans[span] = dict(line)
        elif span in spans:
            spans[span].update(line)
        kind = line.get("kind")
        piece, number = line.get("node"), _round_of(line)
        if isinstance(number, str) and number.strip().isdigit():
            number = int(number.strip())
        if kind == "loop_stop" and isinstance(piece, str) and (
                not isinstance(number, int) or isinstance(number, bool)):
            loose.append((piece, line.get("reason") or line.get("detail") or "stopped"))
            continue
        if not isinstance(piece, str) or not isinstance(number, int) or isinstance(number, bool):
            continue
        if kind == "verdict":
            entry = row(piece, number)
            entry["verdict"] = line.get("verdict")
            entry["passed"] = _text_list(line.get("rubric_pass"))
            entry["failed"] = _text_list(line.get("rubric_fail"))
            entry["sent_back"] = _text_list(line.get("sent_back"))
            epoch = lib.to_epoch(line.get("start") or line.get("ts"))
            if epoch is not None:
                entry["ends"].append(epoch)
        elif kind == "loop_stop":
            row(piece, number)["stopped"] = line.get("reason") or line.get("detail") or "stopped"
        elif kind == "agent_call":
            row(piece, number)

    for record in spans.values():
        piece, number = record.get("node"), _round_of(record)
        if isinstance(number, str) and number.strip().isdigit():
            number = int(number.strip())
        if not isinstance(piece, str) or not isinstance(number, int) or isinstance(number, bool):
            continue
        entry = row(piece, number)
        if record.get("verdict") and entry["verdict"] is None:
            entry["verdict"] = record.get("verdict")
            entry["passed"] = _text_list(record.get("rubric_pass"))
            entry["failed"] = _text_list(record.get("rubric_fail") or record.get("rubric_failed"))
            entry["sent_back"] = _text_list(record.get("sent_back"))
        start = lib.to_epoch(record.get("start"))
        if start is not None:
            entry["starts"].append(start)
        end = lib.to_epoch(record.get("end"))
        if end is not None:
            entry["ends"].append(end)
        elif record.get("status") == "running":
            entry["open"] = True

    for piece, reason in loose:
        numbers = [k[1] for k in rounds if k[0] == piece]
        row(piece, max(numbers) if numbers else 0)["stopped"] = reason

    for entry in rounds.values():
        if entry["stopped"]:
            entry["ended_because"] = entry["stopped"]
        elif entry["verdict"] == "approved":
            entry["ended_because"] = "approved"
        # A round with a verdict is over, even if a call never logged its end.
        has_verdict = entry["verdict"] is not None
        entry["_start"] = min(entry["starts"]) if entry["starts"] else None
        entry["_end"] = (max(entry["ends"]) if entry["ends"] and (has_verdict or not entry["open"])
                         else (INF if entry["open"] or not has_verdict else None))

    keys = sorted(rounds, key=lambda k: (k[0], k[1]))
    result = []
    for key in keys:
        entry = rounds[key]
        side = set()
        if entry["_start"] is not None:
            for other_key, other in rounds.items():
                if other_key[0] == key[0] or other["_start"] is None:
                    continue
                if entry["_start"] < other["_end"] and other["_start"] < entry["_end"]:
                    side.add(other_key[0])
        result.append({"piece": key[0], "round": key[1], "passed": entry["passed"],
                       "failed": entry["failed"], "sent_back": entry["sent_back"],
                       "ended_because": entry["ended_because"], "verdict": entry["verdict"],
                       "side_by_side": sorted(side)})
    return result


def _render(rows):
    if not rows:
        return "No rounds in the log yet.\n"
    out = []
    for r in rows:
        out.append("%s round %d: %s" % (r["piece"], r["round"], r["verdict"] or "no verdict yet"))
        out.append("  passed: %s" % (", ".join(r["passed"]) or "none"))
        out.append("  failed: %s" % (", ".join(r["failed"]) or "none"))
        for text in r["sent_back"]:
            out.append("  sent back: %s" % text)
        if r["ended_because"]:
            out.append("  loop ended: %s" % r["ended_because"])
        if r["side_by_side"]:
            out.append("  ran alongside: %s" % ", ".join(r["side_by_side"]))
    return "\n".join(out) + "\n"


def main(argv):
    argv = list(argv)
    want_json = "--json" in argv
    build = None
    rest = [a for a in argv if a != "--json"]
    if "--build" in rest and rest.index("--build") + 1 < len(rest):
        build = rest[rest.index("--build") + 1]
    try:
        chosen = lib.select_build(build)
    except lib.FactoryError as exc:
        sys.stderr.write(exc.message + "\n")
        return exc.code
    rows = collect(_read(chosen.dir / "trace.jsonl"))
    import design  # the look of each web piece (design.py): Factory never marks it as passed
    if want_json:
        lines, owner_lines = design.record_view(chosen.dir)
        looks = {p: design.piece_state(lines, p, owner_lines)["label"] for p in design.design_pieces(lines)}
        sys.stdout.write(json.dumps({"build": "%s/%s" % (chosen.project, chosen.id),
                                     "rounds": rows, "looks": looks}, indent=2, sort_keys=True) + "\n")
    else:
        sys.stdout.write(_render(rows) + design.loop_lines(chosen.dir))
    return lib.EXIT.OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
