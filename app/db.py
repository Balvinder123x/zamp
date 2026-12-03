"""SQLite persistence: master data (vendors, POs, GRNs, AP ledger), runs, events, audit.

A `Store` wraps one database file. The live app uses data/runtime/ledgerly.db; the
Scenario Lab and the test-suite create throw-away stores seeded from the same CSVs,
so verification never pollutes the live ledger.
"""
from __future__ import annotations

import csv
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .config import POLICY_SPEC, SEED_DIR
from .util import normalize_invoice_number

SCHEMA = """
CREATE TABLE IF NOT EXISTS vendors (
    vendor_id TEXT PRIMARY KEY, legal_name TEXT, gstin TEXT, state_code TEXT, status TEXT,
    status_reason TEXT, bank_name TEXT, account_name TEXT, bank_account TEXT, ifsc TEXT,
    payment_terms_days INTEGER, email TEXT, phone TEXT, category TEXT
);
CREATE TABLE IF NOT EXISTS purchase_orders (
    po_number TEXT PRIMARY KEY, vendor_id TEXT, po_date TEXT, status TEXT,
    requester TEXT, department TEXT, description TEXT
);
CREATE TABLE IF NOT EXISTS po_lines (
    po_number TEXT, line_no INTEGER, description TEXT, hsn TEXT, qty REAL, unit TEXT,
    unit_price REAL, gst_rate REAL, PRIMARY KEY (po_number, line_no)
);
CREATE TABLE IF NOT EXISTS goods_receipts (
    grn_id TEXT, po_number TEXT, line_no INTEGER, qty_received REAL, received_date TEXT
);
CREATE TABLE IF NOT EXISTS ledger (
    ledger_id TEXT PRIMARY KEY, vendor_id TEXT, invoice_number TEXT, invoice_number_norm TEXT,
    invoice_date TEXT, po_number TEXT, taxable_amount REAL, tax_amount REAL, total_amount REAL,
    status TEXT, posted_at TEXT, service_period TEXT, source TEXT, run_id TEXT, file_hash TEXT
);
CREATE TABLE IF NOT EXISTS ledger_lines (
    ledger_id TEXT, po_number TEXT, po_line_no INTEGER, qty REAL, amount REAL
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, created_at TEXT, source TEXT, filename TEXT, file_path TEXT,
    file_hash TEXT, mime TEXT, status TEXT, decision TEXT, final_status TEXT, headline TEXT,
    route_to TEXT, vendor_id TEXT, vendor_name TEXT, invoice_number TEXT, invoice_number_norm TEXT,
    invoice_date TEXT, po_number TEXT, total REAL, engine TEXT, duration_ms INTEGER,
    value_protected REAL DEFAULT 0, result_json TEXT, reviewer TEXT, review_comment TEXT,
    reviewed_at TEXT, error TEXT, sample_id TEXT
);
CREATE TABLE IF NOT EXISTS run_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts TEXT, stage TEXT, kind TEXT,
    status TEXT, message TEXT, data_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_run ON run_events(run_id, id);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, created_at TEXT, kind TEXT,
    to_addr TEXT, subject TEXT, body TEXT, status TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, run_id TEXT, actor TEXT, action TEXT, detail TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _read_csv(name: str) -> list[dict]:
    with open(SEED_DIR / name, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self.dir = Path(path).parent
        for sub in ("exports", "outbox", "uploads", "inbox"):
            (self.dir / sub).mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        with self.conn() as c:
            c.executescript(SCHEMA)
        if not self.scalar("SELECT COUNT(*) FROM vendors"):
            self.seed()

    # -- connection handling -------------------------------------------------
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, check_same_thread=False, timeout=15)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            self._local.conn = c
        return c

    def close(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None

    def q(self, sql: str, params: Iterable = ()) -> list[dict]:
        return [dict(r) for r in self.conn().execute(sql, tuple(params)).fetchall()]

    def one(self, sql: str, params: Iterable = ()) -> dict | None:
        r = self.conn().execute(sql, tuple(params)).fetchone()
        return dict(r) if r else None

    def scalar(self, sql: str, params: Iterable = ()):
        r = self.conn().execute(sql, tuple(params)).fetchone()
        return r[0] if r else None

    def execute(self, sql: str, params: Iterable = ()) -> int:
        with self._write_lock:
            c = self.conn()
            cur = c.execute(sql, tuple(params))
            c.commit()
            return cur.lastrowid

    def insert(self, table: str, row: dict) -> int:
        cols = ", ".join(row)
        ph = ", ".join("?" for _ in row)
        return self.execute(f"INSERT INTO {table} ({cols}) VALUES ({ph})", row.values())

    def update(self, table: str, key: str, key_val: Any, fields: dict) -> None:
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.execute(f"UPDATE {table} SET {sets} WHERE {key} = ?", [*fields.values(), key_val])

    # -- seeding / reset -----------------------------------------------------
    def seed(self) -> None:
        with self._write_lock:
            c = self.conn()
            for t in ("vendors", "purchase_orders", "po_lines", "goods_receipts", "ledger", "ledger_lines"):
                c.execute(f"DELETE FROM {t}")
            for r in _read_csv("vendors.csv"):
                c.execute("INSERT INTO vendors VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    r["vendor_id"], r["legal_name"], r["gstin"], r["state_code"], r["status"], r["status_reason"],
                    r["bank_name"], r["account_name"], r["bank_account"], r["ifsc"], int(r["payment_terms_days"]),
                    r["email"], r["phone"], r["category"]))
            for r in _read_csv("purchase_orders.csv"):
                c.execute("INSERT INTO purchase_orders VALUES (?,?,?,?,?,?,?)", (
                    r["po_number"], r["vendor_id"], r["po_date"], r["status"], r["requester"], r["department"], r["description"]))
            for r in _read_csv("po_lines.csv"):
                c.execute("INSERT INTO po_lines VALUES (?,?,?,?,?,?,?,?)", (
                    r["po_number"], int(r["line_no"]), r["description"], r["hsn"], float(r["qty"]), r["unit"],
                    float(r["unit_price"]), float(r["gst_rate"])))
            for r in _read_csv("goods_receipts.csv"):
                c.execute("INSERT INTO goods_receipts VALUES (?,?,?,?,?)", (
                    r["grn_id"], r["po_number"], int(r["line_no"]), float(r["qty_received"]), r["received_date"]))
            for r in _read_csv("ap_ledger.csv"):
                c.execute("INSERT INTO ledger VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    r["ledger_id"], r["vendor_id"], r["invoice_number"], normalize_invoice_number(r["invoice_number"]),
                    r["invoice_date"], r["po_number"], float(r["taxable_amount"]), float(r["tax_amount"]),
                    float(r["total_amount"]), r["status"], r["posted_at"], r["service_period"] or None,
                    "historical", None, None))
            for r in _read_csv("ledger_lines.csv"):
                c.execute("INSERT INTO ledger_lines VALUES (?,?,?,?,?)", (
                    r["ledger_id"], r["po_number"], int(r["po_line_no"]), float(r["qty"]), float(r["amount"])))
            c.commit()

    def reset_demo(self) -> None:
        """Restore master data + ledger to the seed state and clear all runs."""
        with self._write_lock:
            c = self.conn()
            for t in ("runs", "run_events", "outbox", "audit_log"):
                c.execute(f"DELETE FROM {t}")
            c.commit()
        self.seed()
        self.audit(None, "system", "demo_reset", "Master data, AP ledger and run history restored to seed state")

    # -- settings ------------------------------------------------------------
    def get_policy(self) -> dict:
        stored = {r["key"]: r["value"] for r in self.q("SELECT key, value FROM settings")}
        out = {}
        for key, (default, typ, *_rest) in POLICY_SPEC.items():
            if key in stored:
                raw = json.loads(stored[key])
                out[key] = typ(raw) if typ is not bool else bool(raw)
            else:
                out[key] = default
        return out

    def set_policy(self, values: dict) -> dict:
        for key, val in values.items():
            if key not in POLICY_SPEC:
                continue
            typ = POLICY_SPEC[key][1]
            val = typ(val) if typ is not bool else bool(val)
            self.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                         (key, json.dumps(val)))
        return self.get_policy()

    def reset_policy(self) -> dict:
        self.execute("DELETE FROM settings")
        return self.get_policy()

    # -- master data lookups ---------------------------------------------------
    def vendors(self) -> list[dict]:
        return self.q("SELECT * FROM vendors ORDER BY vendor_id")

    def vendor(self, vendor_id: str) -> dict | None:
        return self.one("SELECT * FROM vendors WHERE vendor_id = ?", (vendor_id,))

    def po(self, po_number: str) -> dict | None:
        po = self.one("SELECT * FROM purchase_orders WHERE po_number = ?", (po_number,))
        if po:
            po["lines"] = self.q("SELECT * FROM po_lines WHERE po_number = ? ORDER BY line_no", (po_number,))
            po["value"] = round(sum(l["qty"] * l["unit_price"] for l in po["lines"]), 2)
        return po

    def pos_for_vendor(self, vendor_id: str, status: str = "OPEN") -> list[dict]:
        rows = self.q("SELECT po_number FROM purchase_orders WHERE vendor_id = ? AND status = ?", (vendor_id, status))
        return [self.po(r["po_number"]) for r in rows]

    def all_pos(self) -> list[dict]:
        out = []
        for r in self.q("SELECT po_number FROM purchase_orders ORDER BY po_number"):
            po = self.po(r["po_number"])
            cons = self.po_consumption(po["po_number"])
            po["billed_value"] = round(sum(v["amount"] for v in cons.values()), 2)
            po["received"] = self.received_qty(po["po_number"])
            for l in po["lines"]:
                l["billed_qty"] = cons.get(l["line_no"], {}).get("qty", 0)
                l["received_qty"] = po["received"].get(l["line_no"], 0)
            vendor = self.vendor(po["vendor_id"])
            po["vendor_name"] = vendor["legal_name"] if vendor else po["vendor_id"]
            out.append(po)
        return out

    def po_consumption(self, po_number: str) -> dict[int, dict]:
        """Quantity and value already billed against each PO line (posted / paid invoices)."""
        rows = self.q(
            "SELECT ll.po_line_no AS line_no, SUM(ll.qty) AS qty, SUM(ll.amount) AS amount, "
            "GROUP_CONCAT(l.invoice_number, ', ') AS invoices "
            "FROM ledger_lines ll JOIN ledger l ON l.ledger_id = ll.ledger_id "
            "WHERE ll.po_number = ? AND l.status IN ('POSTED','PAID') GROUP BY ll.po_line_no", (po_number,))
        return {r["line_no"]: r for r in rows}

    def received_qty(self, po_number: str) -> dict[int, float]:
        rows = self.q("SELECT line_no, SUM(qty_received) AS q FROM goods_receipts WHERE po_number = ? GROUP BY line_no",
                      (po_number,))
        return {r["line_no"]: r["q"] for r in rows}

    def ledger_for_vendor(self, vendor_id: str) -> list[dict]:
        return self.q("SELECT * FROM ledger WHERE vendor_id = ? ORDER BY invoice_date DESC", (vendor_id,))

    def ledger(self) -> list[dict]:
        return self.q("SELECT l.*, v.legal_name AS vendor_name FROM ledger l LEFT JOIN vendors v "
                      "ON v.vendor_id = l.vendor_id ORDER BY posted_at DESC")

    def goods_receipts(self) -> list[dict]:
        return self.q("SELECT * FROM goods_receipts ORDER BY received_date DESC")

    # -- ledger posting ------------------------------------------------------
    def post_to_ledger(self, run_id: str, inv: dict, vendor_id: str, po_number: str | None,
                       line_allocations: list[dict], file_hash: str | None) -> str:
        ledger_id = "LED-" + uuid.uuid4().hex[:6].upper()
        with self._write_lock:
            c = self.conn()
            c.execute("INSERT INTO ledger VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                ledger_id, vendor_id, inv.get("invoice_number"), normalize_invoice_number(inv.get("invoice_number")),
                inv.get("invoice_date"), po_number, inv.get("subtotal"), inv.get("tax_total"), inv.get("total"),
                "POSTED", now_iso(), inv.get("service_period"), "ledgerly", run_id, file_hash))
            for a in line_allocations:
                c.execute("INSERT INTO ledger_lines VALUES (?,?,?,?,?)",
                          (ledger_id, po_number, a["po_line_no"], a["qty"], a["amount"]))
            c.commit()
        return ledger_id

    # -- runs & events -------------------------------------------------------
    def create_run(self, **fields) -> str:
        run_id = fields.pop("run_id", None) or "RUN-" + datetime.now().strftime("%y%m%d") + "-" + uuid.uuid4().hex[:5].upper()
        row = {"run_id": run_id, "created_at": now_iso(), "status": "queued", **fields}
        self.insert("runs", row)
        return run_id

    def run(self, run_id: str) -> dict | None:
        r = self.one("SELECT * FROM runs WHERE run_id = ?", (run_id,))
        if r and r.get("result_json"):
            r["result"] = json.loads(r["result_json"])
        if r:
            r.pop("result_json", None)
        return r

    def runs(self, limit: int = 500) -> list[dict]:
        rows = self.q("SELECT * FROM runs ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,))
        for r in rows:
            r.pop("result_json", None)
        return rows

    def add_event(self, run_id: str, stage: str, kind: str, status: str | None = None,
                  message: str | None = None, data: Any = None) -> int:
        return self.insert("run_events", {
            "run_id": run_id, "ts": now_iso(), "stage": stage, "kind": kind, "status": status,
            "message": message, "data_json": json.dumps(data, default=str) if data is not None else None})

    def events(self, run_id: str, after_id: int = 0) -> list[dict]:
        rows = self.q("SELECT * FROM run_events WHERE run_id = ? AND id > ? ORDER BY id", (run_id, after_id))
        for r in rows:
            r["data"] = json.loads(r.pop("data_json")) if r.get("data_json") else None
        return rows

    # -- outbox & audit ------------------------------------------------------
    def queue_email(self, run_id: str, kind: str, to_addr: str, subject: str, body: str) -> int:
        return self.insert("outbox", {"run_id": run_id, "created_at": now_iso(), "kind": kind, "to_addr": to_addr,
                                      "subject": subject, "body": body, "status": "QUEUED"})

    def audit(self, run_id: str | None, actor: str, action: str, detail: str) -> None:
        self.insert("audit_log", {"ts": now_iso(), "run_id": run_id, "actor": actor, "action": action, "detail": detail})
