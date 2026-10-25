"""Resolve a request email to the subject's current and historical identifiers."""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path

from .normalize import email_link, email_sha256, hash_link, iso, phone_link, user_link


@dataclass
class Identity:
    user_id: str | None
    request_email: str
    names: set[str] = field(default_factory=set)
    emails: set[str] = field(default_factory=set)
    phones: set[str] = field(default_factory=set)
    hashes: set[str] = field(default_factory=set)
    audit_ids: list[str] = field(default_factory=list)   # user_audit_log rows that revealed history

    @property
    def links(self) -> frozenset[str]:
        out = {email_link(e) for e in self.emails} | {hash_link(h) for h in self.hashes}
        out |= {p for p in (phone_link(x) for x in self.phones) if p}
        if self.user_id:
            out.add(user_link(self.user_id))
        return frozenset(out)


class IdentityIndex:
    def __init__(self, identities_csv: Path, audit_csv: Path) -> None:
        with identities_csv.open(encoding="utf-8") as f:
            self.current = {r["user_id"]: r for r in csv.DictReader(f)}
        with audit_csv.open(encoding="utf-8") as f:
            self.audit = [{**r, "event_time": iso(r["event_time"])} for r in csv.DictReader(f)]
        self.by_email: dict[str, str] = {r["email"].strip().lower(): uid for uid, r in self.current.items()}
        for a in self.audit:
            if a["field_name"] == "email":
                self.by_email.setdefault(a["old_value"].strip().lower(), a["user_id"])
                self.by_email.setdefault(a["new_value"].strip().lower(), a["user_id"])

    def owner_index(self) -> dict[str, str]:
        """Typed link (email:/hash:/phone:/user:) -> user_id, over every identity and its whole history."""
        owners: dict[str, str] = {}
        for uid, row in self.current.items():
            for link in self.resolve(row["email"], "9999-12-31T23:59:59Z").links:
                owners.setdefault(link, uid)
        return owners

    def resolve(self, email: str, as_of: str) -> Identity:
        """Identifiers known for the subject at `as_of`: current snapshot plus audited history."""
        email = email.strip().lower()
        uid = self.by_email.get(email)
        ident = Identity(user_id=uid, request_email=email, emails={email})
        ident.hashes.add(email_sha256(email))
        if uid is None:
            return ident
        cur = self.current[uid]
        ident.names.add(cur["name"])
        ident.emails.add(cur["email"].strip().lower())
        ident.phones.add(cur["phone"])
        ident.hashes.add(cur["email_hash"].strip().lower())
        for a in self.audit:
            if a["user_id"] != uid or a["event_time"] > as_of:
                continue
            ident.audit_ids.append(a["audit_id"])
            for value in (a["old_value"], a["new_value"]):
                if a["field_name"] == "email":
                    ident.emails.add(value.strip().lower())
                elif a["field_name"] == "phone":
                    ident.phones.add(value)
                elif a["field_name"] == "email_hash":
                    ident.hashes.add(value.strip().lower())
        ident.hashes |= {email_sha256(e) for e in ident.emails}
        return ident
