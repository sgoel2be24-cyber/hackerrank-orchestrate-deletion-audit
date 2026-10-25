"""Turn source records of any format into normalized Observations.

Two record shapes exist across the evidence:
  * raw records  - a row/document with its own fields (SQL rows, snapshot records, JSON exports)
  * result rows  - a lookup outcome {system, resource_id, record_type, result, subject}
"""
from __future__ import annotations

from typing import Any, Iterable

from ..models import ABSENT, ACTIVE, BLOCKED, DISABLED, PRESENT, Observation
from ..normalize import EMAIL_RE, PHONE_RE, is_null, links_in

SYSTEM_CATEGORY = {
    "account_service": "USER_PROFILE",
    "search_service": "SEARCH_INDEX_ENTRY",
    "cache_service": "CACHE_ENTRY",
    "analytics_platform": "ANALYTICS_PROFILE",
    "support_platform": "SUPPORT_MESSAGE",
    "export_service": "USER_EXPORT",
    "marketing_platform": "MARKETING_PROFILE",
    "email_delivery_service": "EMAIL_DELIVERY_LOG",
    "security_service": "SECURITY_AUDIT_LOG",
    "legal_service": "LEGAL_HOLD_RECORD",
    "backup_service": "BACKUP_ARCHIVE",
    "identity_service": "ACCOUNT_TOMBSTONE",
    "integration_service": "DATA_FLOW",
}

# collection / table name -> (system_id, data category)
COLLECTIONS = {
    "customer_profiles": ("account_service", "USER_PROFILE"),
    "customer_profiles_primary": ("account_service", "USER_PROFILE"),
    "customer_profiles_failover_replica": ("account_service", "USER_PROFILE"),
    "customer_search_documents": ("search_service", "SEARCH_INDEX_ENTRY"),
    "search_documents_primary": ("search_service", "SEARCH_INDEX_ENTRY"),
    "customer_analytics_profiles": ("analytics_platform", "ANALYTICS_PROFILE"),
    "customer_analytics_reports": ("analytics_platform", "ANALYTICS_PROFILE"),
    "support_records": ("support_platform", "SUPPORT_MESSAGE"),
    "support_conversations": ("support_platform", "SUPPORT_MESSAGE"),
    "ticket_attachments": ("support_platform", "SUPPORT_ATTACHMENT"),
    "customer_exports": ("export_service", "USER_EXPORT"),
    "customer_export_jobs": ("export_service", "USER_EXPORT"),
    "connector_subscriptions": ("integration_service", "DATA_FLOW"),
    "connector_configurations": ("integration_service", "DATA_FLOW"),
    "backup_restore_entries": ("backup_service", "BACKUP_ARCHIVE"),
    "backup_catalog": ("backup_service", "BACKUP_ARCHIVE"),
    "security_audit_records": ("security_service", "SECURITY_AUDIT_LOG"),
    "security_audit_events": ("security_service", "SECURITY_AUDIT_LOG"),
    "deleted_customer_references": ("identity_service", "ACCOUNT_TOMBSTONE"),
    "retained_order_records": ("legal_service", "LEGAL_HOLD_RECORD"),
}

# Fields that are direct identifiers wherever they appear.
DIRECT_FIELDS = {
    "full_name", "name", "display_name", "email", "phone", "email_hash", "requester_name",
    "requester_email", "requester_phone", "owner_email", "owner_phone", "customer_email",
    "uploaded_by",
}
# For analytics/telemetry, a stable user reference alone still makes the record attributable.
ATTRIBUTION_FIELDS = {"customer_reference", "user_id", "subject_reference"}
ATTRIBUTABLE_CATEGORIES = {"ANALYTICS_PROFILE", "PRODUCT_TELEMETRY"}
FREE_TEXT_FIELDS = {"message_text", "message_excerpt"}

RESULT_STATUS = {
    "FOUND": PRESENT, "NOT_FOUND": ABSENT, "IDENTIFIABLE": PRESENT, "ANONYMIZED": PRESENT,
    "REDACTED": PRESENT, "ACTIVE": ACTIVE, "DISABLED": DISABLED, "BLOCKED": BLOCKED,
    "DELETED": ABSENT, "ABSENT": ABSENT, "PRESENT": PRESENT,
}
RESULT_EXPOSURE = {"IDENTIFIABLE": frozenset({"declared_identifiable"}), "FOUND": frozenset({"declared_found"})}


def truthy(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "y", "enabled", "allow", "allowed"}


def flatten(record: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in record.items():
        if isinstance(value, dict):
            out.update(flatten(value, f"{prefix}{key}."))
        else:
            out[f"{prefix}{key}"] = value
    return out


def exposed_fields(category: str | None, record: dict[str, Any]) -> frozenset[str]:
    flat = flatten(record)
    exposed = set()
    for key, value in flat.items():
        leaf = key.rsplit(".", 1)[-1]
        if is_null(value):
            continue
        if leaf in DIRECT_FIELDS:
            exposed.add(leaf)
        elif leaf in ATTRIBUTION_FIELDS and category in ATTRIBUTABLE_CATEGORIES:
            exposed.add(leaf)
        elif leaf in FREE_TEXT_FIELDS and (EMAIL_RE.search(str(value)) or PHONE_RE.search(str(value))):
            exposed.add(leaf)
    return frozenset(exposed)


def record_status(category: str | None, record: dict[str, Any]) -> str:
    if category == "DATA_FLOW":
        return ACTIVE if truthy(record.get("enabled")) else DISABLED
    if category == "BACKUP_ARCHIVE":
        return ACTIVE if truthy(record.get("restore_allowed")) else BLOCKED
    if str(record.get("account_status", "")).upper() == "DELETED" and category == "USER_PROFILE":
        return ABSENT
    return PRESENT


def record_observation(*, evidence_id: str, captured_at: str, observed_at: str, system_id: str,
                       category: str | None, record: dict[str, Any], source: str,
                       extra_links: Iterable[str] = ()) -> Observation | None:
    resource_id = str(record.get("resource_id") or "").strip()
    if not resource_id:
        return None
    return Observation(
        evidence_id=evidence_id, captured_at=captured_at, observed_at=observed_at,
        system_id=system_id, resource_id=resource_id,
        status=record_status(category, record), category=category,
        links=frozenset(links_in(record) | set(extra_links)),
        exposed=exposed_fields(category, record), source=source)


def result_observation(*, evidence_id: str, captured_at: str, observed_at: str, system_id: str,
                       resource_id: str, record_type: str | None, result: str, subject: str | None,
                       source: str) -> Observation | None:
    status = RESULT_STATUS.get(result.strip().upper())
    if status is None or not resource_id:
        return None
    return Observation(
        evidence_id=evidence_id, captured_at=captured_at, observed_at=observed_at,
        system_id=system_id, resource_id=resource_id.strip(), status=status,
        category=(record_type or SYSTEM_CATEGORY.get(system_id)),
        links=frozenset(links_in(subject)), exposed=RESULT_EXPOSURE.get(result.strip().upper(), frozenset()),
        source=source)
