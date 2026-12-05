"""SQLite persistence. Each transition and its audit event commit together."""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import json
import sqlite3
from time import monotonic
from uuid import uuid4

ACTIVE = ("queued", "running")


class Conflict(Exception):
    pass


class Missing(Exception):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


def wire(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":"), default=lambda x: x.isoformat())


def digest(obj):
    return sha256(wire(obj).encode()).hexdigest()


def parsed(row, *fields):
    result = dict(row)
    for field in fields:
        if result.get(field) is not None:
            result[field] = json.loads(result[field])
    return result


class Store:
    def __init__(self, path, *, organization_id="lorp"):
        self.path = Path(path)
        self.organization_id = organization_id

    def connect(self):
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def transaction(self, *, write=False):
        conn = self.connect()
        try:
            if write:
                conn.execute("BEGIN IMMEDIATE")
            with conn:
                yield conn
        finally:
            conn.close()

    def migrate(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            current = conn.execute("PRAGMA user_version").fetchone()[0]
            paths = sorted(Path(__file__).with_name("migrations").glob("*.sql"))
            if current > len(paths):
                raise RuntimeError("database is newer than service migrations")
            for number, path in enumerate(paths, 1):
                if number > current:
                    conn.executescript(
                        "BEGIN IMMEDIATE;\n"+path.read_text(encoding="utf-8")
                        +f"\nPRAGMA user_version={number};\nCOMMIT;"
                    )

    @staticmethod
    def _row(conn, query, values):
        row = conn.execute(query, values).fetchone()
        if row is None:
            raise Missing("record not found")
        return row

    @staticmethod
    def _event(conn, actor, action, ref, details=None):
        conn.execute("INSERT INTO audit(actor,action,ref,details,created_at) VALUES (?,?,?,?,?)",
                     (actor,action,ref,wire(details or {}),now()))

    def recover(self):
        with self.transaction(write=True) as conn:
            rows = conn.execute("SELECT id FROM runs WHERE status IN ('queued','running')").fetchall()
            for row in rows:
                self._finish(conn,row["id"],"failed",None,"prior service process interrupted",())

    def put_snapshot(self, scope, payload, context, facts, *, actor, seed=False, activate=False, history_only=False):
        key = digest([scope,payload,context,facts])
        p = payload["problem"]
        with self.transaction(write=True) as conn:
            added = conn.execute(
                "INSERT OR IGNORE INTO snapshots VALUES (?,?,?,?,?,?,?,?)",
                (key,scope,p["version"],p["as_of"],p["provenance"],wire(payload),wire(context),now()),
            ).rowcount
            if added:
                conn.executemany("INSERT INTO facts VALUES (?,?,?,?)", (
                    (key,kind,ref,wire(data)) for kind,ref,data in facts))
                self._event(conn,actor,"snapshot_created",key,{"scope":scope})
            if history_only:
                return key
            prev = conn.execute("SELECT snapshot_id FROM heads WHERE scope=?", (scope,)).fetchone()
            if prev is None:
                conn.execute("INSERT INTO heads VALUES (?,?)",(scope,key))
            elif (added or activate) and not seed and prev[0] != key:
                conn.execute("UPDATE heads SET snapshot_id=? WHERE scope=?",(key,scope))
                self._mark_drafts_stale(conn, prev[0])
                self._event(conn,actor,"snapshot_head_changed",key,{"previous":prev[0]})
        return key

    def retire_heads(self, active_scopes, *, derived_prefix=None, base_scope=None):
        with self.transaction(write=True) as conn:
            current = conn.execute("""SELECT h.scope,h.snapshot_id,
                    json_extract(s.context, '$.base_snapshot_id') AS base_snapshot_id
                    FROM heads h JOIN snapshots s ON s.id=h.snapshot_id ORDER BY h.scope""").fetchall()
            active_base = next((row["snapshot_id"] for row in current if row["scope"] == base_scope), None)
            for row in current:
                if (row["scope"] in active_scopes or derived_prefix is not None and active_base is not None
                        and row["scope"].startswith(derived_prefix) and row["base_snapshot_id"] == active_base):
                    continue
                conn.execute("DELETE FROM heads WHERE scope=?", (row["scope"],))
                self._mark_drafts_stale(conn, row["snapshot_id"])
                self._event(conn, "fixture", "snapshot_head_retired", row["snapshot_id"], {"scope": row["scope"]})

    @staticmethod
    def _mark_drafts_stale(conn, snapshot_id):
        conn.execute("""UPDATE drafts SET status='stale' WHERE status IN ('draft','requires_approval')
                     AND run_id IN (SELECT id FROM runs WHERE snapshot_id=?)""", (snapshot_id,))

    def snapshot(self, key):
        with self.transaction() as c:
            return parsed(self._row(c,"SELECT * FROM snapshots WHERE id=?",(key,)),"payload","context")

    def snapshot_head(self, scope):
        with self.transaction() as c:
            return self._row(c,"SELECT snapshot_id FROM heads WHERE scope=?",(scope,))[0]

    def list_snapshots(self, *, current_only=False):
        with self.transaction() as c:
            return [dict(row) for row in c.execute("""SELECT s.id,s.scope,s.version,s.as_of,s.provenance,
              s.created_at,COALESCE(h.snapshot_id=s.id,0) AS current FROM snapshots s LEFT JOIN heads h USING(scope)
              WHERE NOT ? OR h.snapshot_id=s.id
              ORDER BY s.created_at DESC LIMIT 100""", (current_only,))]

    def facts(self, key, kind):
        self.snapshot(key)
        with self.transaction() as c:
            return [{"id":row["ref"],"data":json.loads(row["data"])} for row in
                    c.execute("SELECT ref,data FROM facts WHERE snapshot_id=? AND kind=? ORDER BY ref",(key,kind))]

    def put_forecast(self, payload):
        key = digest(payload)
        with self.transaction(write=True) as c:
            c.execute("INSERT OR IGNORE INTO forecast_versions VALUES (?,?,?)",(key,wire(payload),now()))
        return key

    def forecast(self, key):
        with self.transaction() as c:
            return json.loads(self._row(c,"SELECT payload FROM forecast_versions WHERE id=?",(key,))[0])

    def enqueue(self, snapshot, forecast, actor, algorithm, parameters, maximum):
        with self.transaction(write=True) as c:
            size = c.execute("SELECT COUNT(*) FROM runs WHERE status IN ('queued','running')").fetchone()[0]
            if size >= maximum:
                raise Conflict("compute queue is full")
            key = uuid4().hex
            c.execute("""INSERT INTO runs(id,snapshot_id,forecast_id,actor,algorithm,parameters,status,created_at)
                         VALUES (?,?,?,?,?,?,'queued',?)""",
                      (key,snapshot,forecast,actor,algorithm,wire(parameters),now()))
            self._event(c,actor,"run_queued",key)
        return key

    def start(self,key):
        with self.transaction(write=True) as c:
            changed = c.execute("UPDATE runs SET status='running',started_at=? WHERE id=? AND status='queued'",
                                (now(),key)).rowcount
            if changed:
                self._event(c,"worker","run_started",key)
            return bool(changed)

    def run(self,key, *, result=False):
        fields = "*" if result else """id,snapshot_id,forecast_id,actor,algorithm,parameters,status,error,
                                        created_at,started_at,finished_at"""
        with self.transaction() as c:
            row = self._row(c,f"SELECT {fields} FROM runs WHERE id=?",(key,))
            return parsed(row,"parameters","result")

    def finish(self,key,status,result=None,error=None,alternatives=(),actor="worker", *, deadline=None,
               binding=None):
        with self.transaction(write=True) as c:
            if binding is not None:
                has_owner = c.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='organization_owner'"
                ).fetchone()
                if has_owner:
                    owner = self._row(c, "SELECT organization_id FROM organization_owner WHERE id=1", ())
                    if owner[0] != self.organization_id:
                        raise Conflict("run organization binding changed")
                elif self.organization_id != "lorp":
                    raise Conflict("run organization binding unavailable")
                row = self._row(c, """SELECT r.snapshot_id, r.forecast_id,
                    json_extract(s.context, '$.forecast_id') AS bound_forecast
                    FROM runs r JOIN snapshots s ON s.id=r.snapshot_id WHERE r.id=?""", (key,))
                if tuple(row) != (*binding, binding[1]):
                    raise Conflict("run snapshot binding changed")
            if deadline is None:
                return self._finish(c,key,status,result,error,alternatives,actor)
            c.execute("SAVEPOINT final_result")
            changed = self._finish(c,key,status,result,error,alternatives,actor) if monotonic() < deadline else False
            if monotonic() >= deadline:
                c.execute("ROLLBACK TO final_result")
                changed = self._finish(c,key,"timed_out",None,"wall budget expired",())
            c.execute("RELEASE final_result")
            return changed

    def _finish(self,c,key,status,result,error,alternatives,actor="worker"):
        changed = c.execute("""UPDATE runs SET status=?,result=?,error=?,finished_at=?
                    WHERE id=? AND status IN ('queued','running')""",
                    (status,wire(result) if result is not None else None,error,now(),key)).rowcount
        if changed:
            c.executemany("INSERT INTO alternatives VALUES (?,?,?,?,?,?)", (
                (key,a["id"],wire(a["plan"]),wire(a["independent"]),wire(a["kpis"]),a["status"])
                for a in alternatives))
            self._event(c,actor,"run_"+status,key,{"reason":error})
        return bool(changed)

    def alternatives(self,key):
        self.run(key)
        with self.transaction() as c:
            return [parsed(row,"plan","independent","kpis") for row in c.execute(
                "SELECT * FROM alternatives WHERE run_id=? ORDER BY id",(key,))]

    @staticmethod
    def _active_snapshot(c, snapshot):
        return bool(c.execute("SELECT 1 FROM heads WHERE snapshot_id=?",(snapshot,)).fetchone())

    def create_draft(self,run,alternative,actor):
        key = uuid4().hex
        with self.transaction(write=True) as c:
            row = self._row(c,"""SELECT a.status,r.status AS run_status,r.snapshot_id
                               FROM alternatives a JOIN runs r ON r.id=a.run_id
                               WHERE a.run_id=? AND a.id=?""",(run,alternative))
            if (row["status"] != "verified" or row["run_status"] != "verified"
                    or not self._active_snapshot(c,row["snapshot_id"])):
                raise Conflict("only a verified alternative from the active snapshot can be drafted")
            c.execute("INSERT INTO drafts VALUES (?,?,?,?,'draft',?)",(key,run,alternative,actor,now()))
            self._event(c,actor,"draft_created",key,{"run_id":run})
        return key

    def draft(self,key):
        with self.transaction() as c:
            row = self._row(c,"""SELECT d.*,r.snapshot_id,r.forecast_id,
                              x.action AS decision,x.reason,x.actor AS decided_by
                              FROM drafts d JOIN runs r ON r.id=d.run_id
                              LEFT JOIN decisions x ON x.draft_id=d.id WHERE d.id=?""",(key,))
            return dict(row) | {"operationally_authorized":False,
                                "is_current":self._active_snapshot(c,row["snapshot_id"])}

    def transition(self,key,actor,action,reason=""):
        with self.transaction(write=True) as c:
            row = self._row(c,"""SELECT d.actor,d.status,r.snapshot_id FROM drafts d
                                      JOIN runs r ON r.id=d.run_id WHERE d.id=?""",(key,))
            if not self._active_snapshot(c,row["snapshot_id"]):
                raise Conflict("draft snapshot is stale")
            if action == "submit":
                if actor != row["actor"] or row["status"] != "draft":
                    raise Conflict("only its author can submit a draft once")
                status = "requires_approval"
            else:
                if actor == row["actor"] or row["status"] != "requires_approval":
                    raise Conflict("draft needs an independent approver and a pending decision")
                status = "prototype_approved" if action=="approve" else "rejected"
                c.execute("INSERT INTO decisions VALUES (?,?,?,?,?)",(key,actor,action,reason,now()))
            c.execute("UPDATE drafts SET status=? WHERE id=?",(status,key))
            self._event(c,actor,"draft_"+status,key,{"decision":action})
        return self.draft(key)

    def history(self, kind, *, limit, before_id=None, snapshot_id=None, scope=None, status=None):
        statements = {
            "runs": ("runs h JOIN snapshots s ON s.id=h.snapshot_id", "h.snapshot_id", "h.forecast_id"),
            "drafts": ("drafts h JOIN runs r ON r.id=h.run_id JOIN snapshots s ON s.id=r.snapshot_id",
                       "r.snapshot_id", "r.forecast_id"),
        }
        source, snapshot, forecast = statements[kind]
        conditions = []
        parameters = []
        for field, argument in ((snapshot, snapshot_id), ("s.scope", scope), ("h.status", status)):
            if argument is not None:
                conditions.append(f"{field}=?")
                parameters.append(argument)
        with self.transaction() as conn:
            if before_id is not None:
                before = self._row(conn, f"SELECT created_at, id FROM {kind} WHERE id=?", (before_id,))
                conditions.append("(h.created_at,h.id)<(?,?)")
                parameters.extend(before)
            where = " WHERE " + " AND ".join(conditions) if conditions else ""
            fields = f"h.id, {snapshot} AS snapshot_id, {forecast} AS forecast_id, s.scope, h.status, h.created_at, h.actor"
            rows = conn.execute(f"SELECT {fields} FROM {source}{where} ORDER BY h.created_at DESC,h.id DESC LIMIT ?",
                                (*parameters, limit+1)).fetchall()
        return {"items": [dict(row) for row in rows[:limit]],
                "next_before_id":rows[limit-1]["id"] if len(rows)>limit else None}

    def audit(self, limit):
        with self.transaction() as c:
            return [parsed(r,"details") for r in c.execute(
                "SELECT * FROM audit ORDER BY id DESC LIMIT ?",(limit,))]
