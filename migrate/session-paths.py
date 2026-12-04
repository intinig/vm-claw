#!/usr/bin/env python3
"""Rehome the absolute paths left in OpenClaw's session-store rows by the move from another home (issue #10).

The bot switch (migrate/state-paths.py, pinned to 2026.9.7) did not cover two session-store columns that still name
OLD/.openclaw: the media receipts in session_nodes.entry_json (restartRecoveryTerminalDeliveryEvidence[].payloads[]
.mediaUrls[]) and the workspace paths in session_entry_snapshots.value_json (systemPromptReport). From 2026.12 doctor's
session repair stops with "EACCES: lstat" on them, because OLD is another account's home the bot cannot enter.

  plan  --old OLD --new NEW [--state DIR]   counts what apply would change; read-only
  apply --old OLD --new NEW [--state DIR]   backs up each database it changes (<db>.pre-session-paths-<ts>.bak),
                                            then rewrites in one transaction per database

DIR (default NEW/.openclaw) holds agents/*/agent/openclaw-agent.sqlite. A JSON string value that is OLD/.openclaw or
starts with OLD/.openclaw/ becomes NEW/.openclaw…; everything else in the row stays byte for byte (the replacement is
textual and anchored at the value's opening quote, then checked against a parsed rewrite). History tables
(transcripts and the rest) stay as they are. Run it with the gateway stopped.

The session-store imports done in the old home left run manifests in DIR/session-sqlite-migration-runs that name
OLD/.openclaw paths, and 2026.12 doctor stats them: EACCES there is what stops its session repair. apply moves each
such manifest, with its <run>.failure.json/.md reports, to DIR/backups/session-sqlite-migration-runs-pre-session-paths-
<ts>/. They are set aside, not rewritten: their file identities (device, inode) are the old machine's, so rehomed paths
would show doctor archives that no longer match them; set aside, doctor sees what it saw when OLD was absent.

Exit 0 on success, 1 on a refusal, 2 on a usage error. Prints agent ids, table.column names and counts: never a row
value. Python 3.9+, standard library only.
"""
import argparse
import glob
import json
import os
import re
import sqlite3
import sys
import time

COLUMNS = (("session_nodes", "entry_json", "session_key"),
           ("session_entry_snapshots", "value_json", "session_key, field"))
RUNS = "session-sqlite-migration-runs"


def rewrite_value(v, old, new):
    if isinstance(v, str):
        return (new + v[len(old):], 1) if v == old or v.startswith(old + "/") else (v, 0)
    if isinstance(v, list):
        out, n = [], 0
        for x in v:
            y, k = rewrite_value(x, old, new)
            out.append(y)
            n += k
        return out, n
    if isinstance(v, dict):
        out, n = {}, 0
        for key, x in v.items():
            y, k = rewrite_value(x, old, new)
            out[key] = y
            n += k
        return out, n
    return v, 0


def rewrite_text(raw, old, new):
    """Returns (new_raw, values_changed). JSON.stringify writes '/' unescaped, so a path value is the literal text."""
    # Not after a backslash: an escaped quote inside text (he said \"OLD/...\") does not open a value.
    pattern = re.compile(r'(?<!\\)"' + re.escape(old) + '(?=[/"])')
    out, n = pattern.subn('"' + new.replace("\\", "\\\\"), raw)
    expected, m = rewrite_value(json.loads(raw), old, new)
    if n != m or json.loads(out) != expected:
        raise ValueError("textual rewrite disagrees with the parsed rewrite")
    return out, n


def plan_db(con, old, new):
    changes = []   # (table, column, key_cols, key_values, new_raw, values)
    counts = {}
    for table, column, keys in COLUMNS:
        rows = con.execute(f"select {keys}, {column} from {table} where instr({column}, ?) > 0", ('"' + old,)).fetchall()
        nrows = nvalues = 0
        for row in rows:
            out, n = rewrite_text(row[-1], old, new)
            if n:
                changes.append((table, column, keys, row[:-1], out))
                nrows += 1
                nvalues += n
        counts[(table, column)] = (nrows, nvalues)
    return changes, counts


def old_home_manifests(runs, old):
    """Each run manifest that names OLD/.openclaw as a JSON value, as [manifest, its failure reports...]."""
    if not os.path.isdir(runs):
        return []
    value = re.compile(rb'(?<!\\)"' + re.escape(old.encode()) + rb'(?=[/"])')
    sets = []
    for name in sorted(os.listdir(runs)):
        if not name.endswith(".json") or name.endswith(".failure.json"):
            continue
        with open(os.path.join(runs, name), "rb") as f:
            if not value.search(f.read()):
                continue
        stem = name[:-len(".json")]
        sets.append([name] + [c for c in (stem + ".failure.json", stem + ".failure.md")
                              if os.path.exists(os.path.join(runs, c))])
    return sets


def main(argv):
    ap = argparse.ArgumentParser(prog="session-paths.py")
    ap.add_argument("mode", choices=("plan", "apply"))
    ap.add_argument("--old", required=True)
    ap.add_argument("--new", required=True)
    ap.add_argument("--state")
    a = ap.parse_args(argv)
    old = a.old.rstrip("/") + "/.openclaw"
    new = a.new.rstrip("/") + "/.openclaw"
    state = a.state or new
    dbs = sorted(glob.glob(os.path.join(state, "agents", "*", "agent", "openclaw-agent.sqlite")))
    if not dbs:
        print(f"session-paths: refused: no agent databases under {state}/agents/*/agent", file=sys.stderr)
        return 1
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    for db in dbs:
        agent = os.path.basename(os.path.dirname(os.path.dirname(db)))
        con = sqlite3.connect(db, isolation_level=None)
        try:
            changes, counts = plan_db(con, old, new)
            for (table, column), (nrows, nvalues) in counts.items():
                print(f"{agent}: {table}.{column}: {nrows} row(s), {nvalues} value(s)")
            if a.mode == "plan" or not changes:
                continue
            bak = sqlite3.connect(f"{db}.pre-session-paths-{stamp}.bak")
            con.backup(bak)
            bak.close()
            con.execute("begin immediate")
            for table, column, keys, key_values, out in changes:
                where = " and ".join(f"{k.strip()} = ?" for k in keys.split(","))
                con.execute(f"update {table} set {column} = ? where {where}", (out, *key_values))
            con.execute("commit")
            print(f"{agent}: applied; backup {os.path.basename(db)}.pre-session-paths-{stamp}.bak")
        finally:
            con.close()
    runs = os.path.join(state, RUNS)
    sets = old_home_manifests(runs, old)
    files = [name for s in sets for name in s]
    print(f"{RUNS}: {len(sets)} manifest(s) name the old home"
          + (f" ({len(files)} file(s) with failure reports)" if sets else ""))
    if a.mode == "apply" and sets:
        aside = os.path.join(state, "backups", f"{RUNS}-pre-session-paths-{stamp}")
        os.makedirs(aside)
        os.chmod(aside, 0o700)
        for name in files:
            os.rename(os.path.join(runs, name), os.path.join(aside, name))
        print(f"{RUNS}: moved {len(files)} file(s) to backups/{os.path.basename(aside)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
