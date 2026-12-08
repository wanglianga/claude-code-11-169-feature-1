"""演练剧本共享基元：Script 结果容器、演员账号与运单定位辅助。

独立于 scenarios.py / repair_scenarios.py，避免两个剧本包相互导入形成循环。
"""
from __future__ import annotations

from typing import Any

from . import db, domain


class Script:
    def __init__(self, key: str, title: str, desc: str):
        self.key = key
        self.title = title
        self.desc = desc
        self.trace: list[dict[str, Any]] = []
        self.checks: list[dict[str, Any]] = []

    def log(self, ts: str, action: str, detail: Any = None, ok: bool = True) -> None:
        self.trace.append({"seq": len(self.trace) + 1, "ts": ts, "action": action,
                           "detail": detail if detail is not None else {}, "ok": ok})

    def check(self, name: str, ok: bool, detail: Any = None) -> None:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail if detail is not None else {}})

    def result(self, final: dict[str, Any], ok: bool | None = None,
               protocol: str | None = "APPROVE_RESERVE_V1") -> dict[str, Any]:
        all_ok = all(c["ok"] for c in self.checks) if self.checks else True
        out = {"key": self.key, "title": self.title, "description": self.desc,
               "trace": self.trace, "checks": self.checks,
               "final": final, "ok": all_ok if ok is None else (all_ok and ok)}
        if protocol is not None:
            out["protocol"] = protocol
        return out


def ensure_users(ids: list[tuple[str, str, str]]) -> None:
    pw = db.hash_password("demo123")
    with db.txn() as conn:
        for uid, username, name in ids:
            conn.execute(
                "INSERT OR IGNORE INTO users(id,username,password_hash,name,role,note) VALUES(?,?,?,?, 'customer','剧本演员')",
                (uid, username, pw, name),
            )


def shipment_id(rma_id: str, tracking: str) -> str:
    d = domain.rma_detail(rma_id)
    for sh in d["shipments"]:
        if sh["tracking_no"] == tracking:
            return sh["id"]
    raise RuntimeError(f"shipment {tracking} not found for {rma_id}")


# 兼容旧名称（既有剧本/测试以 _shipment_id 引用）
_shipment_id = shipment_id
