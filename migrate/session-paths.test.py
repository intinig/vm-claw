#!/usr/bin/env python3
"""Tests for migrate/session-paths.py on fixture agent databases (the two session-store tables it touches, plus a
history table it must leave alone), with made-up rows.
Run: python3 migrate/session-paths.test.py (Python 3.9+, stdlib only). Nothing outside a temp dir is touched."""
import glob
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "session-paths.py")
OLD = "/Users/admin"
MARK = "made-up-row-value"   # planted in rows: never printed

SCHEMA = """
create table session_nodes (session_key text primary key, current_session_id text not null, entry_json text not null,
  snapshot_revision integer not null default 0);
create table session_entry_snapshots (session_key text not null, field text not null, value_json text not null,
  primary key (session_key, field));
create table transcript_events (session_id text not null, seq integer not null, event_json text not null,
  primary key (session_id, seq));
"""


def js(o):   # what JSON.stringify writes
    return json.dumps(o, separators=(",", ":"), ensure_ascii=False)


class SessionPathsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="session-paths-test.")
        self.new = os.path.join(self.tmp, "home", "sebastian")
        self.state = os.path.join(self.new, ".openclaw")
        self.dbs = {}
        for agent in ("main", "vera"):
            d = os.path.join(self.state, "agents", agent, "agent")
            os.makedirs(d)
            self.dbs[agent] = os.path.join(d, "openclaw-agent.sqlite")
            con = sqlite3.connect(self.dbs[agent])
            con.executescript(SCHEMA)
            con.commit()
            con.close()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def put(self, agent, sql, args):
        con = sqlite3.connect(self.dbs[agent])
        con.execute(sql, args)
        con.commit()
        con.close()

    def get(self, agent, sql, args=()):
        con = sqlite3.connect(self.dbs[agent])
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def run_script(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True)

    def entry(self, media, note="see " + OLD + "/.openclaw/x for details"):
        # A note mentioning the old home mid-string is text, not a path value: it stays.
        return {"label": MARK, "restartRecoveryTerminalDeliveryEvidence": [
            {"payloads": [{"mediaUrls": media, "text": note, "ratio": 1e-07}]}]}

    def test_apply_rehomes_media_paths_in_session_entries(self):
        e = self.entry([OLD + "/.openclaw/media/a.jpg"])
        self.put("main", "insert into session_nodes values (?,?,?,3)", ("agent:main:main", "s1", js(e)))
        r = self.run_script("apply", "--old", OLD, "--new", self.new, "--state", self.state)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(self.get("main", "select entry_json from session_nodes")[0][0])
        ev = got["restartRecoveryTerminalDeliveryEvidence"][0]["payloads"][0]
        self.assertEqual(ev["mediaUrls"], [self.new + "/.openclaw/media/a.jpg"])
        self.assertEqual(ev["text"], "see " + OLD + "/.openclaw/x for details")

    def test_apply_rehomes_workspace_paths_in_snapshots(self):
        report = {"workspaceDir": OLD + "/.openclaw/workspace",
                  "files": [{"path": OLD + "/.openclaw/workspace/AGENTS.md"}], "who": MARK}
        self.put("vera", "insert into session_nodes values (?,?,?,1)", ("agent:vera:main", "s2", js({"label": MARK})))
        self.put("vera", "insert into session_entry_snapshots values (?,?,?)",
                 ("agent:vera:main", "systemPromptReport", js(report)))
        r = self.run_script("apply", "--old", OLD, "--new", self.new, "--state", self.state)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(self.get("vera", "select value_json from session_entry_snapshots")[0][0])
        self.assertEqual(got["workspaceDir"], self.new + "/.openclaw/workspace")
        self.assertEqual(got["files"][0]["path"], self.new + "/.openclaw/workspace/AGENTS.md")

    def test_apply_keeps_everything_else_byte_identical(self):
        # The exponent form and key order are JSON.stringify's; a parse-and-dump round trip would change them.
        e = self.entry([OLD + "/.openclaw/media/a.jpg", "/Users/administrator/.openclaw/b.jpg",
                        OLD + "/elsewhere/c.jpg", OLD + "/.openclawish/d.jpg"])
        raw = js(e).replace("1e-07", "1e-7")
        self.put("main", "insert into session_nodes values (?,?,?,7)", ("k", "s", raw))
        self.assertEqual(self.run_script("apply", "--old", OLD, "--new", self.new, "--state", self.state).returncode, 0)
        got = self.get("main", "select entry_json, snapshot_revision from session_nodes")[0]
        self.assertEqual(got[0], raw.replace('"' + OLD + "/.openclaw/media/a.jpg", '"' + self.new + "/.openclaw/media/a.jpg"))
        self.assertEqual(got[1], 7)

    def test_a_quoted_path_inside_text_stays(self):
        e = self.entry([OLD + "/.openclaw/media/a.jpg"], note='he said "' + OLD + '/.openclaw/x" twice')
        self.put("main", "insert into session_nodes values (?,?,?,0)", ("k", "s", js(e)))
        r = self.run_script("apply", "--old", OLD, "--new", self.new, "--state", self.state)
        self.assertEqual(r.returncode, 0, r.stderr)
        ev = json.loads(self.get("main", "select entry_json from session_nodes")[0][0])
        p = ev["restartRecoveryTerminalDeliveryEvidence"][0]["payloads"][0]
        self.assertEqual(p["text"], 'he said "' + OLD + '/.openclaw/x" twice')
        self.assertEqual(p["mediaUrls"], [self.new + "/.openclaw/media/a.jpg"])

    def test_apply_leaves_history_tables_alone(self):
        ev = js({"message": {"path": OLD + "/.openclaw/workspace/MEMORY.md"}})
        self.put("main", "insert into transcript_events values (?,?,?)", ("s1", 1, ev))
        self.assertEqual(self.run_script("apply", "--old", OLD, "--new", self.new, "--state", self.state).returncode, 0)
        self.assertEqual(self.get("main", "select event_json from transcript_events")[0][0], ev)

    def test_plan_counts_and_changes_nothing(self):
        raw = js(self.entry([OLD + "/.openclaw/media/a.jpg", OLD + "/.openclaw/media/b.jpg"]))
        self.put("main", "insert into session_nodes values (?,?,?,0)", ("k", "s", raw))
        r = self.run_script("plan", "--old", OLD, "--new", self.new, "--state", self.state)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("main: session_nodes.entry_json: 1 row(s), 2 value(s)", r.stdout)
        self.assertIn("vera: session_nodes.entry_json: 0 row(s), 0 value(s)", r.stdout)
        self.assertEqual(self.get("main", "select entry_json from session_nodes")[0][0], raw)
        self.assertEqual(glob.glob(self.dbs["main"] + ".*"), [])

    def test_apply_backs_up_each_changed_database_first(self):
        raw = js(self.entry([OLD + "/.openclaw/media/a.jpg"]))
        self.put("main", "insert into session_nodes values (?,?,?,0)", ("k", "s", raw))
        r = self.run_script("apply", "--old", OLD, "--new", self.new, "--state", self.state)
        self.assertEqual(r.returncode, 0, r.stderr)
        baks = glob.glob(self.dbs["main"] + ".pre-session-paths-*.bak")
        self.assertEqual(len(baks), 1)
        con = sqlite3.connect(baks[0])
        self.assertEqual(con.execute("select entry_json from session_nodes").fetchone()[0], raw)
        con.close()
        self.assertEqual(glob.glob(self.dbs["vera"] + ".pre-session-paths-*.bak"), [])

    def test_output_never_carries_row_values(self):
        self.put("main", "insert into session_nodes values (?,?,?,0)",
                 ("agent:main:" + MARK, "s", js(self.entry([OLD + "/.openclaw/media/" + MARK + ".jpg"]))))
        for mode in ("plan", "apply"):
            r = self.run_script(mode, "--old", OLD, "--new", self.new, "--state", self.state)
            self.assertNotIn(MARK, r.stdout + r.stderr)

    def test_a_second_apply_finds_nothing(self):
        self.put("main", "insert into session_nodes values (?,?,?,0)",
                 ("k", "s", js(self.entry([OLD + "/.openclaw/media/a.jpg"]))))
        self.assertEqual(self.run_script("apply", "--old", OLD, "--new", self.new, "--state", self.state).returncode, 0)
        r = self.run_script("plan", "--old", OLD, "--new", self.new, "--state", self.state)
        self.assertIn("main: session_nodes.entry_json: 0 row(s), 0 value(s)", r.stdout)

    def runs(self, files):
        d = os.path.join(self.state, "session-sqlite-migration-runs")
        os.makedirs(d, exist_ok=True)
        for name, text in files.items():
            with open(os.path.join(d, name), "w") as f:
                f.write(text)
        return d

    def old_manifest(self, home=OLD):
        return js({"runId": MARK, "targets": [{"storePath": home + "/.openclaw/agents/main/sessions/sessions.json",
                                               "sqlitePath": home + "/.openclaw/agents/main/agent/openclaw-agent.sqlite"}]})

    def test_apply_sets_aside_run_manifests_that_name_the_old_home(self):
        files = {"session-sqlite-1-a.json": self.old_manifest(),
                 "session-sqlite-1-a.failure.json": js({"runId": "session-sqlite-1-a"}),
                 "session-sqlite-1-a.failure.md": "# failed\n",
                 "startup-migration-b.json": js({"targets": [{"sqlitePath": self.state + "/agents/main/x.sqlite"}]}),
                 "session-sqlite-2-c.json": self.old_manifest("/Users/administrator")}
        d = self.runs(files)
        r = self.run_script("apply", "--old", OLD, "--new", self.new, "--state", self.state)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(os.listdir(d)), ["session-sqlite-2-c.json", "startup-migration-b.json"])
        aside = glob.glob(os.path.join(self.state, "backups", "session-sqlite-migration-runs-pre-session-paths-*"))
        self.assertEqual(len(aside), 1)
        self.assertEqual(oct(os.stat(aside[0]).st_mode & 0o777), "0o700")
        moved = sorted(os.listdir(aside[0]))
        self.assertEqual(moved, ["session-sqlite-1-a.failure.json", "session-sqlite-1-a.failure.md", "session-sqlite-1-a.json"])
        for name in moved:
            with open(os.path.join(aside[0], name)) as f:
                self.assertEqual(f.read(), files[name])
        self.assertIn("session-sqlite-migration-runs: 1 manifest(s) name the old home (3 file(s) with failure reports)",
                      r.stdout)

    def test_plan_counts_old_home_manifests_and_moves_nothing(self):
        d = self.runs({"session-sqlite-1-a.json": self.old_manifest()})
        r = self.run_script("plan", "--old", OLD, "--new", self.new, "--state", self.state)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("session-sqlite-migration-runs: 1 manifest(s) name the old home (1 file(s) with failure reports)",
                      r.stdout)
        self.assertEqual(os.listdir(d), ["session-sqlite-1-a.json"])
        self.assertFalse(os.path.exists(os.path.join(self.state, "backups")))

    def test_a_second_apply_finds_no_manifests(self):
        self.runs({"session-sqlite-1-a.json": self.old_manifest()})
        self.assertEqual(self.run_script("apply", "--old", OLD, "--new", self.new, "--state", self.state).returncode, 0)
        r = self.run_script("apply", "--old", OLD, "--new", self.new, "--state", self.state)
        self.assertIn("session-sqlite-migration-runs: 0 manifest(s) name the old home", r.stdout)
        self.assertEqual(len(glob.glob(os.path.join(self.state, "backups", "*"))), 1)

    def test_refuses_a_state_dir_without_agent_databases(self):
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        r = self.run_script("plan", "--old", OLD, "--new", self.new, "--state", empty)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no agent databases", r.stderr)

    def test_usage_error_exits_2(self):
        self.assertEqual(self.run_script("frobnicate").returncode, 2)


if __name__ == "__main__":
    unittest.main(verbosity=1)
