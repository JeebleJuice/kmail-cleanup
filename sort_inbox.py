#!/usr/bin/env python3
"""Preview or organize KMail messages across normal account folders.

No message is permanently deleted. Run without --apply to preview.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime
from email.utils import parseaddr
from pathlib import Path

import classify_kmail as mail


HERE = Path(__file__).resolve().parent
CONFIG = mail.CONFIG
RESOURCE = str(CONFIG["resource"])
ACCOUNT_ROOT = int(CONFIG["account_root_id"])
ACCOUNT_ROOT_NAME = str(CONFIG["account_root_name"])
INBOX = int(CONFIG["inbox_id"])
INBOX_NAME = str(CONFIG.get("inbox_name", "INBOX"))
REVIEW = int(CONFIG["review_id"])
REVIEW_NAME = str(CONFIG["review_name"])
RECEIPTS = int(CONFIG["receipts_id"])
RECEIPTS_NAME = str(CONFIG.get("receipts_name", "Receipts"))
SUPPORT = int(CONFIG["support_id"])
SUPPORT_NAME = str(CONFIG.get("support_name", "Support"))
CAREER = int(CONFIG["career_id"])
CAREER_NAME = str(CONFIG.get("career_name", "Career"))
MOVER = HERE / "kmail_cleanup_move"
DESTINATIONS = {
    "review": (REVIEW, REVIEW_NAME),
    "receipts": (RECEIPTS, RECEIPTS_NAME),
    "support": (SUPPORT, SUPPORT_NAME),
    "career": (CAREER, CAREER_NAME),
}


def configured_accounts() -> list[dict]:
    accounts = CONFIG.get("accounts")
    if not accounts:
        accounts = [{
            "resource": RESOURCE,
            "account_root_id": ACCOUNT_ROOT,
            "account_root_name": ACCOUNT_ROOT_NAME,
            "inbox_id": INBOX,
            "inbox_name": INBOX_NAME,
            "sent_id": int(CONFIG["sent_id"]),
            "review_id": REVIEW,
            "review_name": REVIEW_NAME,
            "receipts_id": RECEIPTS,
            "receipts_name": RECEIPTS_NAME,
            "support_id": SUPPORT,
            "support_name": SUPPORT_NAME,
            "career_id": CAREER,
            "career_name": CAREER_NAME,
        }]
    required_ids = (
        "account_root_id", "inbox_id", "sent_id", "review_id", "receipts_id", "support_id", "career_id",
    )
    required_names = (
        "resource", "account_root_name", "inbox_name", "review_name", "receipts_name", "support_name", "career_name",
    )
    normalized: list[dict] = []
    for raw in accounts:
        if not isinstance(raw, dict):
            raise RuntimeError("Each configured account must be an object")
        account = dict(raw)
        try:
            for key in required_ids:
                account[key] = int(account[key])
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("Every account needs positive folder IDs") from exc
        if any(account[key] <= 0 for key in required_ids):
            raise RuntimeError("Every account needs positive folder IDs")
        if any(not str(account.get(key, "")).strip() for key in required_names):
            raise RuntimeError("Every account needs resource, account, and folder names")
        normalized.append(account)
    if len({account["resource"] for account in normalized}) != len(normalized):
        raise RuntimeError("Configured account resources must be unique")
    return normalized


ACCOUNTS = configured_accounts()
BLOCKED_SENDERS_PATH = Path(CONFIG.get("blocked_senders_file", HERE / "blocked_senders.json")).expanduser()


def load_blocked_senders() -> set[str]:
    try:
        values = json.loads(BLOCKED_SENDERS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read blocked senders: {exc}") from exc
    if not isinstance(values, list) or any(not isinstance(value, str) or "@" not in value for value in values):
        raise RuntimeError("Blocked senders file must be a JSON list of email addresses")
    return {value.casefold() for value in values}


BLOCKED_SENDERS = load_blocked_senders()
EXCLUDED_SOURCE_NAMES = {
    "deleted",
    "drafts",
    "junk",
    "notes",
    "outbox",
    "sync issues",
}

CUSTOM_RULES = CONFIG.get("cleanup_rules", [])
PROTECTED_SUBJECT = re.compile(CONFIG.get("protected_subject_pattern", r"(?!)"), re.I)
ENABLED_PRESETS = set(CONFIG.get("enabled_presets", ["newsletters", "promotions", "notifications"]))
CATEGORY_PRESETS = {
    "bulk-mail": "newsletters",
    "advertisement": "promotions",
    "notification": "notifications",
}
AI_SETTINGS = CONFIG.get("ai_settings", {})
TRAINING_EXAMPLES = CONFIG.get("training_examples", [])
RECEIPT_STRONG = re.compile(
    r"(?:"
    r"\b(?:receipt|order confirmation|purchase confirmation|"
    r"payment (?:confirmation|received|successful)|betaling (?:modtaget|gennemført)|"
    r"betaling bekræftet|paid invoice|faktura betalt|tax invoice|"
    r"(?:thanks?|thank you) for (?:your )?(?:[\w-]+ ){0,4}(?:order|purchase)|"
    r"tak for (?:din bestilling|din ordre|dit køb)|"
    r"(?:we(?:'|’)ve |we )?received your (?:new )?(?:[\w-]+ ){0,4}order|"
    r"order (?:has been )?received|dit seneste køb)\b|"
    r"\b(?:købs?|billet)?kvittering(?:en|er|e)?\b|"
    r"\b(?:betalings|ordre)bekræftelse\b|"
    r"\bbekræftelse af køb\b|"
    r"\b(?:din|your) (?:faktura|invoice) fra\b|"
    r"\b(?:your |din )?ord(?:er|re)(?:n)?\b.{0,80}"
    r"\b(?:confirmed|received|completed|placed|shipped|dispatched|delivered|"
    r"bekræftet|modtaget|gennemført|sendt|afsendt|leveret|"
    r"skickat|levererat|på väg|på vej|"
    r"on (?:its|the) way)\b|"
    r"\b(?:package|shipment|pakke|pakken|paket|forsendelse)\b.{0,80}"
    r"\b(?:shipped|dispatched|delivered|sendt|afsendt|leveret|"
    r"skickat|levererat|out for delivery|on (?:its|the) way|på väg|på vej)\b|"
    r"\bshipping update for order\b|"
    r"\border tracking number is ready\b|"
    r"\bvi har leveret (?:en|din) pakke\b|"
    r"\bdin ordre\b.{0,80}\bregistreret hos\b|"
    r"\bleveringsinfo\b.{0,40}\bordre\b|"
    r"\btickets? (?:are|is) attached\b.{0,80}\border (?:number|nr)\b|"
    r"\bher er din e-bog\b.{0,80}\bordrenr\b|"
    r"\bdin bestilling fra den\b|"
    r"\btrack-and-trace\b.{0,80}\bordre\b|"
    r"\bspore din bestilling\b|"
    r"\bforventet levering\b.{0,80}\bordrenummer\b|"
    r"\blicenskode\b.{0,80}\bordrenummer\b|"
    r"\bkontrakt og betingelser\b.{0,80}\bordrenr\b|"
    r"\binformation om din ordre\b|"
    r"\blink til ordre\b|"
    r"\bmelding om (?:forsendelse|hændelse)\b.{0,80}\bsporingsnummer\b|"
    r"\bvedr\. din bestilling\b|"
    r"^din ordre\s+[A-Z0-9-]+$"
    r")",
    re.I,
)
RECEIPT_UNSAFE = re.compile(
    r"\b(?:unpaid|payment due|overdue|past due|failed|declined|cancelled|canceled|"
    r"refund|return|action required|reminder|påmindelse|forfalden|ubetalt|afvist|mislykket|"
    r"review|rate|feedback|survey|anmeld|bedøm|undersøgelse|din mening)\b",
    re.I,
)
SUPPORT_SENDER = re.compile(
    r"(?:^|[._+\-])(?:support|help|customer(?:care|service)|service)(?:[._+\-]|@)", re.I
)
SUPPORT_SUBJECT = re.compile(
    r"\b(?:support|help|problem|issue|not working|doesn['’]?t work|won['’]?t work|broken|"
    r"defect(?:ive)?|warranty|replacement|repair|refund|return|rma|complaint|not charging|"
    r"charging problem|reklamation|garanti|defekt|virker ikke|ombytning|reparation|returnering)\b",
    re.I,
)
SUPPORT_UNSAFE = re.compile(
    r"\b(?:job|career|position|application submitted|ansøgning|stilling|vacancy|activation code|"
    r"verify (?:your )?account|account verification)\b",
    re.I,
)
CAREER_SENDER = re.compile(
    r"(?:recruit|rekrutt|talent|career|easycruit|teamtailor|smartrecruiters|recruitee|"
    r"successfactors|hr-manager|hr-skyen|hr-on|emply|ashbyhq|job\.sp|jobs2web)",
    re.I,
)
CAREER_SUBJECT = re.compile(
    r"\b(?:jobansøgning|job application|"
    r"tak for din ansøgning|(?:thanks?|thank you) for (?:your )?application|"
    r"we (?:have )?received your application|vi har modtaget din ansøgning|"
    r"vedr(?:ørende|\.) din ansøgning|regarding your application|"
    r"opdatering på din ansøgning|update on your application|application status update|"
    r"application submitted|your application (?:to|for)|din kopi af ansøgningen|"
    r"afslag på (?:din )?ansøgning|application for .{0,80}(?:developer|engineer)|"
    r"ansøgning (?:til|for).{0,80}(?:stillingen|jobbet)|"
    r"(?:stilling|position).{0,80}(?:ansøgning|application))\b",
    re.I,
)
CAREER_STATUS = re.compile(
    r"\b(?:interview|jobsamtale|update on position|application update|"
    r"det blev desværre ikke|unfortunately|not (?:a )?match|offer|tilbud)\b",
    re.I,
)
CAREER_UNSAFE = re.compile(
    r"\b(?:bacheloruddannelse|studieplads|optagelse|gsk|kortbetalinger|"
    r"university admission|university application|college application)\b",
    re.I,
)
CAREER_EDUCATION_SENDER = re.compile(r"@(?:kvuc\.dk|brock\.dk|adm\.aau\.dk|optagelse\.dk|itu\.dk)$", re.I)
CAREER_JOB_CONTEXT = re.compile(r"\b(?:job|jobbet|stilling(?:en)?|position|recruit|rekrutt)\b", re.I)
BUILT_IN_TRAINING_CONTEXT = [
    {"sender": "billing@merchant.example", "subject": "Your receipt for a completed purchase", "label": "receipt"},
    {"sender": "betaling@butik.example", "subject": "Kvittering for dit køb", "label": "receipt"},
    {"sender": "payments@merchant.example", "subject": "Payment confirmation transaction completed", "label": "receipt"},
    {"sender": "ordre@butik.example", "subject": "Ordrebekræftelse betaling gennemført", "label": "receipt"},
    {"sender": "billing@merchant.example", "subject": "Paid tax invoice", "label": "receipt"},
    {"sender": "billing@merchant.example", "subject": "Payment due action required", "label": "keep"},
    {"sender": "billing@merchant.example", "subject": "Invoice overdue reminder", "label": "keep"},
    {"sender": "security@merchant.example", "subject": "Payment failed update your card", "label": "keep"},
    {"sender": "returns@merchant.example", "subject": "Refund pending return received", "label": "keep"},
    {"sender": "shipping@merchant.example", "subject": "Shipping update order dispatched", "label": "keep"},
]


def learning_features(sender: str, subject: str) -> list[str]:
    sender = sender.casefold()
    domain = sender.rsplit("@", 1)[-1] if "@" in sender else ""
    words = re.findall(r"[^\W_]{3,}", subject.casefold(), re.UNICODE)[:40]
    features = [f"word:{word}" for word in words]
    if sender:
        features.append(f"sender:{sender}")
    if domain:
        features.append(f"domain:{domain}")
    return features


def learned_prediction(sender: str, subject: str) -> tuple[str, float] | None:
    if not AI_SETTINGS.get("enabled", False):
        return None
    labels = ("keep", "clean", "receipt")
    examples = BUILT_IN_TRAINING_CONTEXT + [item for item in TRAINING_EXAMPLES if item.get("label") in labels]
    minimum = int(AI_SETTINGS.get("min_examples_per_class", 4))
    documents = {label: [item for item in examples if item["label"] == label] for label in labels}
    active_labels = [label for label in labels if len(documents[label]) >= minimum]
    if len(active_labels) < 2:
        return None

    counts = {label: Counter() for label in active_labels}
    totals = {label: 0 for label in active_labels}
    vocabulary: set[str] = set()
    active_examples = sum(len(documents[label]) for label in active_labels)
    for label in active_labels:
        for item in documents[label]:
            features = learning_features(str(item.get("sender", "")), str(item.get("subject", "")))
            counts[label].update(features)
            totals[label] += len(features)
            vocabulary.update(features)
    features = learning_features(sender, subject)
    if not features or not vocabulary:
        return None
    scores: dict[str, float] = {}
    for label in active_labels:
        scores[label] = math.log((len(documents[label]) + 1) / (active_examples + len(active_labels)))
        denominator = totals[label] + len(vocabulary)
        scores[label] += sum(math.log((counts[label][feature] + 1) / denominator) for feature in features)
    highest = max(scores, key=scores.get)
    confidence = 1 / sum(math.exp(max(score - scores[highest], -60)) for score in scores.values())
    threshold = float(AI_SETTINGS.get("confidence_threshold", 0.9))
    return (highest, confidence) if confidence >= threshold else None


def classify_receipt(msg) -> str | None:
    subject = mail.clean_header(msg.get("subject"))
    sender = parseaddr(mail.clean_header(msg.get("from")))[1].lower()
    if RECEIPT_UNSAFE.search(subject):
        return None
    if RECEIPT_STRONG.search(subject):
        return "receipt or completed purchase"
    return None


def classify_support(msg) -> str | None:
    subject = mail.clean_header(msg.get("subject"))
    sender = parseaddr(mail.clean_header(msg.get("from")))[1].lower()
    if SUPPORT_UNSAFE.search(subject):
        return None
    if SUPPORT_SENDER.search(sender) and SUPPORT_SUBJECT.search(subject):
        return "product support conversation"
    if re.search(r"\b(?:support ticket|warranty claim|rma)\b", subject, re.I):
        return "product support conversation"
    return None


def classify_career(msg) -> str | None:
    subject = mail.clean_header(msg.get("subject"))
    sender = parseaddr(mail.clean_header(msg.get("from")))[1].lower()
    if CAREER_UNSAFE.search(subject):
        return None
    if CAREER_EDUCATION_SENDER.search(sender) and not CAREER_JOB_CONTEXT.search(subject):
        return None
    if CAREER_SUBJECT.search(subject):
        return "job application correspondence"
    if CAREER_SENDER.search(sender) and CAREER_STATUS.search(subject):
        return "job application status or interview"
    return None


def header_message_ids(msg, fields: tuple[str, ...]) -> set[str]:
    values = " ".join(
        str(value)
        for field in fields
        for value in msg.get_all(field, [])
    )
    return {value.casefold() for value in re.findall(r"<[^>]+>", values)}


def thread_item_ids(records: list[dict], classifier) -> set[str]:
    """Return every message connected to a directly recognized message."""
    parents = list(range(len(records)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(left: int, right: int) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parents[right_root] = left_root

    owners: dict[str, int] = {}
    for index, record in enumerate(records):
        identifiers = header_message_ids(
            record["message"],
            ("message-id", "in-reply-to", "references"),
        )
        for identifier in identifiers:
            if identifier in owners:
                union(index, owners[identifier])
            else:
                owners[identifier] = index

    matching_roots = {
        find(index)
        for index, record in enumerate(records)
        if classifier(record["message"])
    }
    return {
        record["akonadi_id"]
        for index, record in enumerate(records)
        if find(index) in matching_roots
    }


def support_thread_item_ids(records: list[dict]) -> set[str]:
    return thread_item_ids(records, classify_support)


def career_thread_item_ids(records: list[dict]) -> set[str]:
    return thread_item_ids(records, classify_career)


def db(sql: str) -> list[list[str]]:
    return mail.query(sql)


def one(sql: str) -> str:
    rows = db(sql)
    if len(rows) != 1 or len(rows[0]) != 1:
        raise RuntimeError(f"Unexpected database result for {sql!r}")
    return rows[0][0]


def mailbox_collections(account: dict | None = None) -> list[tuple[int, str]]:
    account = account or ACCOUNTS[0]
    resource = str(account["resource"]).replace("'", "''")
    rows = db(
        "SELECT c.id,CONVERT(c.name USING utf8mb4) "
        "FROM collectiontable c JOIN resourcetable r ON r.id=c.resourceId "
        f"WHERE c.parentId={account['account_root_id']} AND r.name='{resource}' ORDER BY c.id"
    )
    return [
        (int(collection_id), name)
        for collection_id, name in rows
        if name.casefold() not in EXCLUDED_SOURCE_NAMES
    ]


def mailbox_records() -> tuple[list[dict], int]:
    records: list[dict] = []
    skipped = 0
    for account in ACCOUNTS:
        for collection_id, collection_name in mailbox_collections(account):
            for item_id, uid, date, size, reference in mail.message_rows(collection_id):
                if not uid or uid == "NULL":
                    skipped += 1
                    continue
                msg = mail.load_headers(reference)
                if msg is None:
                    skipped += 1
                    continue
                records.append({
                    "akonadi_id": item_id,
                    "imap_uid": uid,
                    "date": date,
                    "size": size,
                    "source_id": str(collection_id),
                    "source_name": collection_name,
                    "account": account,
                    "message": msg,
                })
    return records, skipped


def classified_mailbox_records(records: list[dict], contacts_by_account: dict[int, set[str]]) -> list[dict[str, str]]:
    support_items: set[str] = set()
    career_items: set[str] = set()
    for account in ACCOUNTS:
        account_records = [
            record for record in records
            if record["account"]["account_root_id"] == account["account_root_id"]
        ]
        support_items.update(support_thread_item_ids(account_records))
        career_items.update(career_thread_item_ids(account_records))
    classified: list[dict[str, str]] = []
    for record in records:
        account = record["account"]
        contacts = contacts_by_account[account["account_root_id"]]
        msg = record["message"]
        direct_support = classify_support(msg)
        support_reason = direct_support or (
            "product support conversation thread"
            if record["akonadi_id"] in support_items
            else None
        )
        direct_career = classify_career(msg)
        career_reason = direct_career or (
            "job application conversation thread"
            if record["akonadi_id"] in career_items
            else None
        )
        receipt_reason = classify_receipt(msg)
        configured_reason = classify(msg, contacts)
        if support_reason:
            destination = "support"
            reason = support_reason
        elif career_reason:
            destination = "career"
            reason = career_reason
        elif receipt_reason:
            destination = "receipts"
            reason = receipt_reason
        elif configured_reason:
            destination = "review"
            reason = configured_reason
        else:
            continue
        destination_id = int(account[f"{destination}_id"])
        if int(record["source_id"]) == destination_id:
            continue
        sender_address = parseaddr(mail.clean_header(msg.get("from")))[1].casefold()
        generic_category, _generic_reason = mail.classify(msg, contacts)
        classified.append({
            "akonadi_id": record["akonadi_id"],
            "imap_uid": record["imap_uid"],
            "source_id": record["source_id"],
            "source_name": record["source_name"],
            "account_root_id": str(account["account_root_id"]),
            "account_name": str(account["account_root_name"]),
            "destination": destination,
            "destination_id": str(destination_id),
            "destination_name": str(account[f"{destination}_name"]),
            "reason": reason,
            "sender": mail.clean_header(msg.get("from")),
            "sender_address": sender_address,
            "block_sender": "yes" if destination == "review" and generic_category == "advertisement" else "",
            "subject": mail.clean_header(msg.get("subject")),
        })
    return classified


def validate_account() -> None:
    for account in ACCOUNTS:
        ids = [account["account_root_id"], account["inbox_id"], account["sent_id"]]
        ids += [account[f"{name}_id"] for name in ("review", "receipts", "support", "career")]
        rows = db(
            "SELECT c.id,CONVERT(c.name USING utf8mb4),IFNULL(c.parentId,0),r.name "
            "FROM collectiontable c JOIN resourcetable r ON r.id=c.resourceId "
            f"WHERE c.id IN ({','.join(map(str, ids))})"
        )
        found = {row[0]: row[1:] for row in rows}
        expected = {
            str(account["account_root_id"]): [str(account["account_root_name"]), "0", str(account["resource"])],
            str(account["inbox_id"]): [str(account["inbox_name"]), str(account["account_root_id"]), str(account["resource"])],
            str(account["sent_id"]): ["Sent", str(account["account_root_id"]), str(account["resource"])],
        }
        for name in ("review", "receipts", "support", "career"):
            expected[str(account[f"{name}_id"])] = [
                str(account[f"{name}_name"]), str(account["account_root_id"]), str(account["resource"]),
            ]
        if found != expected:
            raise RuntimeError(
                f"Account/folder IDs changed for {account['account_root_name']}. "
                f"Refusing to run. Found: {rows!r}"
            )
    if not MOVER.is_file():
        raise RuntimeError(f"Akonadi mover is missing: {MOVER}")


def classify(msg, contacts: set[str]) -> str | None:
    subject = mail.clean_header(msg.get("subject"))
    from_header = mail.clean_header(msg.get("from"))
    sender = parseaddr(from_header)[1].lower()
    domain = sender.rsplit("@", 1)[-1]

    for rule in CUSTOM_RULES:
        senders = {value.lower() for value in rule.get("senders", [])}
        domains = {value.lower() for value in rule.get("domains", [])}
        suffixes = tuple(value.lower() for value in rule.get("domain_suffixes", []))
        if senders and sender not in senders:
            continue
        if domains and domain not in domains:
            continue
        if suffixes and not any(domain == suffix or domain.endswith(f".{suffix}") for suffix in suffixes):
            continue
        if rule.get("subject_pattern") and not re.search(rule["subject_pattern"], subject, re.I):
            continue
        if rule.get("exclude_subject_pattern") and re.search(rule["exclude_subject_pattern"], subject, re.I):
            continue
        if rule.get("exclude_subject_exact") and subject.casefold() == rule["exclude_subject_exact"].casefold():
            continue
        return str(rule.get("reason", "configured cleanup rule"))

    if PROTECTED_SUBJECT.search(subject):
        return None
    if sender in BLOCKED_SENDERS:
        return "blocked advertising sender"
    prediction = learned_prediction(sender, subject)
    if prediction:
        label, confidence = prediction
        return f"learned preference ({confidence:.0%})" if label == "clean" else None
    category, reason = mail.classify(msg, contacts)
    preset = CATEGORY_PRESETS.get(category)
    return reason if preset in ENABLED_PRESETS else None


def message_examples(limit: int) -> list[dict[str, str]]:
    contacts = {
        account["account_root_id"]: mail.sent_contacts(account["sent_id"])
        for account in ACCOUNTS
    }
    records, _skipped = mailbox_records()
    candidates = {
        row["akonadi_id"]: row
        for row in classified_mailbox_records(records, contacts)
    }
    examples: list[dict[str, str]] = []
    for record in sorted(records, key=lambda item: int(item["akonadi_id"]), reverse=True):
        if len(examples) >= limit:
            break
        item_id = record["akonadi_id"]
        msg = record["message"]
        from_header = mail.clean_header(msg.get("from"))
        sender = parseaddr(from_header)[1].lower()
        account_contacts = contacts[record["account"]["account_root_id"]]
        category, generic_reason = mail.classify(msg, account_contacts)
        candidate = candidates.get(item_id)
        destination = candidate["destination"] if candidate else "keep"
        examples.append(
            {
                "akonadi_id": item_id,
                "imap_uid": record["imap_uid"],
                "date": record["date"],
                "account_name": record["account"]["account_root_name"],
                "sender": sender or from_header,
                "from": from_header,
                "subject": mail.clean_header(msg.get("subject")),
                "classification": "remove" if destination != "keep" else "keep",
                "destination": destination,
                "reason": candidate["reason"] if candidate else generic_reason,
                "generic_category": category,
            }
        )
    return examples


def write_report(rows: list[dict[str, str]], inspected: int, skipped: int) -> Path:
    run_dir = HERE / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    run_dir.mkdir(parents=True, exist_ok=False)
    path = run_dir / "candidates.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "akonadi_id",
                "imap_uid",
                "source_id",
                "source_name",
                "account_root_id",
                "account_name",
                "destination",
                "destination_id",
                "destination_name",
                "reason",
                "sender",
                "sender_address",
                "block_sender",
                "subject",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)
    counts = Counter(row["reason"] for row in rows)
    destinations = Counter(row["destination"] for row in rows)
    summary = [f"Inspected: {inspected}", f"Candidates: {len(rows)}", f"Skipped uncached/unreadable: {skipped}"]
    summary += [
        f"To Support: {destinations['support']}",
        f"To Receipts: {destinations['receipts']}",
        f"To Career: {destinations['career']}",
        f"To Review: {destinations['review']}",
    ]
    summary += [f"{reason}: {count}" for reason, count in counts.most_common()]
    (run_dir / "summary.txt").write_text("\n".join(summary) + "\n", encoding="utf-8")
    print("\n".join(summary))
    print(f"Review the exact list: {path}")
    return path


def remember_blocked_senders(rows: list[dict[str, str]]) -> int:
    additions = {
        row.get("sender_address", "").casefold()
        for row in rows
        if row.get("block_sender") == "yes" and "@" in row.get("sender_address", "")
    }
    additions -= BLOCKED_SENDERS
    if not additions:
        return 0
    values = sorted(BLOCKED_SENDERS | additions)
    BLOCKED_SENDERS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = BLOCKED_SENDERS_PATH.with_suffix(BLOCKED_SENDERS_PATH.suffix + ".tmp")
    temporary.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")
    temporary.replace(BLOCKED_SENDERS_PATH)
    BLOCKED_SENDERS.update(additions)
    return len(additions)


def assert_current_batch(batch: list[dict[str, str]]) -> None:
    ids = ",".join(row["akonadi_id"] for row in batch)
    current = {
        item_id: (uid, dirty, collection_id)
        for item_id, uid, dirty, collection_id in db(
            "SELECT id,CONVERT(remoteId USING utf8mb4),dirty,collectionId FROM pimitemtable "
            f"WHERE id IN ({ids})"
        )
    }
    for row in batch:
        expected = (row["imap_uid"], "0", row["source_id"])
        if current.get(row["akonadi_id"]) != expected:
            raise RuntimeError(
                f"Source folder changed since preview at item {row['akonadi_id']}; stopped"
            )


def reconcile_report(rows: list[dict[str, str]]) -> tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, str]]]:
    """Split preview rows into pending, already filed, and changed rows."""
    current: dict[str, tuple[str, str, str]] = {}
    for start in range(0, len(rows), 250):
        ids = ",".join(row["akonadi_id"] for row in rows[start:start + 250])
        if not ids:
            continue
        current.update({
            item_id: (uid, dirty, collection_id)
            for item_id, uid, dirty, collection_id in db(
                "SELECT id,CONVERT(remoteId USING utf8mb4),dirty,collectionId FROM pimitemtable "
                f"WHERE id IN ({ids})"
            )
        })
    pending: list[dict[str, str]] = []
    already_filed: list[dict[str, str]] = []
    changed: list[dict[str, str]] = []
    for row in rows:
        state = current.get(row["akonadi_id"])
        destination_id = row.get("destination_id") or str(DESTINATIONS[row["destination"]][0])
        if state == (row["imap_uid"], "0", row["source_id"]):
            pending.append(row)
        elif state is not None and state[2] == destination_id:
            already_filed.append(row)
        else:
            changed.append(row)
    return pending, already_filed, changed


def load_report(report: Path) -> list[dict[str, str]]:
    report = report.resolve()
    if report.name != "candidates.csv" or report.parent.parent != (HERE / "runs").resolve():
        raise RuntimeError("Report must be a candidates.csv from this script's runs directory")
    if not (report.parent / "summary.txt").is_file():
        raise RuntimeError("Preview summary is missing; refusing to use it")
    with report.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    legacy_fields = {"akonadi_id", "imap_uid", "reason", "sender", "subject"}
    routed_fields = legacy_fields | {"destination"}
    source_fields = routed_fields | {"source_id", "source_name"}
    account_fields = source_fields | {
        "account_root_id", "account_name", "destination_id", "destination_name",
    }
    blocking_fields = account_fields | {"sender_address", "block_sender"}
    if any(set(row) not in (legacy_fields, routed_fields, source_fields, account_fields, blocking_fields) for row in rows):
        raise RuntimeError("Preview CSV has unexpected columns")
    if any(row.get("destination", "review") not in {"review", "receipts", "support", "career"} for row in rows):
        raise RuntimeError("Preview CSV has an invalid destination")
    for row in rows:
        row.setdefault("destination", "review")
        row.setdefault("source_id", str(INBOX))
        row.setdefault("source_name", INBOX_NAME)
        row.setdefault("account_root_id", str(ACCOUNT_ROOT))
        row.setdefault("account_name", ACCOUNT_ROOT_NAME)
        row.setdefault("destination_id", str(DESTINATIONS[row["destination"]][0]))
        row.setdefault("destination_name", DESTINATIONS[row["destination"]][1])
        row.setdefault("sender_address", parseaddr(row.get("sender", ""))[1].casefold())
        row.setdefault("block_sender", "")
        if row["block_sender"] not in {"", "yes"}:
            raise RuntimeError("Preview CSV has an invalid sender-blocking decision")
    if any(
        not row["akonadi_id"].isdigit()
        or not row["imap_uid"].isdigit()
        or not row["source_id"].isdigit()
        or not row["account_root_id"].isdigit()
        or not row["destination_id"].isdigit()
        for row in rows
    ):
        raise RuntimeError("Preview CSV has an invalid item ID or IMAP UID")
    if len({row["akonadi_id"] for row in rows}) != len(rows):
        raise RuntimeError("Preview CSV has duplicate item IDs")
    accounts = {str(account["account_root_id"]): account for account in ACCOUNTS}
    for row in rows:
        account = accounts.get(row["account_root_id"])
        if account is None or (
            row["account_name"] != account["account_root_name"]
            or row["destination_id"] != str(account[f"{row['destination']}_id"])
            or row["destination_name"] != account[f"{row['destination']}_name"]
        ):
            raise RuntimeError("Preview CSV account or destination identity does not match configuration")
    return rows


def wait_for_ack(batch: list[dict[str, str]], timeout: int, destination_id: int) -> None:
    ids = ",".join(row["akonadi_id"] for row in batch)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = db(
            "SELECT id,dirty,remoteId IS NOT NULL FROM pimitemtable "
            f"WHERE collectionId={destination_id} AND id IN ({ids})"
        )
        if len(rows) == len(batch) and all(dirty == "0" and has_uid == "1" for _, dirty, has_uid in rows):
            return
        time.sleep(2)
    raise RuntimeError("Outlook did not acknowledge this batch in time; stopped. Do not rerun blindly.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="file matches from the most recent mailbox preview")
    parser.add_argument("--report", type=Path, help="with --apply, use this preview CSV instead of the most recent one")
    parser.add_argument("--status", action="store_true", help="report how many previewed messages are still actionable")
    parser.add_argument("--batch-size", type=int, default=100, help="messages per acknowledged batch (default: 100)")
    parser.add_argument("--timeout", type=int, default=120, help="seconds to wait for each batch (default: 120)")
    parser.add_argument("--examples", action="store_true", help="print recent mailbox headers as JSON for the desktop app")
    parser.add_argument("--limit", type=int, default=100, help="maximum examples returned with --examples (default: 100)")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 250 or args.timeout < 10:
        parser.error("batch size must be 1–250 and timeout at least 10 seconds")
    if args.report and not (args.apply or args.status):
        parser.error("--report requires --apply or --status")
    if args.status and (args.apply or args.examples):
        parser.error("--status cannot be combined with --apply or --examples")
    if args.status and not args.report:
        parser.error("--status requires --report")
    if args.examples and args.apply:
        parser.error("--examples cannot be combined with --apply")
    if not 1 <= args.limit <= 500:
        parser.error("limit must be 1–500")

    validate_account()
    if args.status:
        report = args.report.resolve()
        rows = load_report(report)
        pending, already_filed, changed = reconcile_report(rows)
        print(json.dumps({
            "id": report.parent.name,
            "original": len(rows),
            "pending": len(pending),
            "already_filed": len(already_filed),
            "changed": len(changed),
        }))
        return 0
    if args.examples:
        print(json.dumps(message_examples(args.limit), ensure_ascii=False))
        return 0
    if not args.apply:
        contacts = {
            account["account_root_id"]: mail.sent_contacts(account["sent_id"])
            for account in ACCOUNTS
        }
        records, skipped = mailbox_records()
        rows = classified_mailbox_records(records, contacts)
        report = write_report(rows, len(records) + skipped, skipped)
        print("Dry run: no mail moved. Rerun with --apply after reviewing the CSV.")
        return 0

    if args.report:
        report = args.report.resolve()
    else:
        reports = sorted((HERE / "runs").glob("*/candidates.csv"))
        if not reports:
            raise RuntimeError("No preview found; run without --apply first")
        report = reports[-1]
    rows = load_report(report)
    original_count = len(rows)
    rows, already_filed, changed = reconcile_report(rows)
    if changed:
        raise RuntimeError(
            f"{len(changed)} message(s) changed or are still syncing since preview; run a new preview"
        )
    print(f"Applying reviewed report: {report} ({len(rows)} of {original_count} messages still pending)", flush=True)
    if already_filed:
        print(f"Skipped {len(already_filed)} message(s) already filed.", flush=True)
    if not rows:
        print("Nothing to move.")
        return 0
    destination_ids = sorted({
        account[f"{name}_id"]
        for account in ACCOUNTS
        for name in ("review", "receipts", "support", "career")
    })
    if one(
        "SELECT COUNT(*) FROM pimitemtable WHERE collectionId IN "
        f"({','.join(map(str, destination_ids))}) AND dirty=1"
    ) != "0":
        raise RuntimeError("A destination folder already has unacknowledged changes; resolve those first")
    for start in range(0, len(rows), args.batch_size):
        assert_current_batch(rows[start:start + args.batch_size])

    moved = 0
    routes = sorted({
        (row["account_root_id"], row["source_id"], row["destination"],
         row["destination_id"], row["destination_name"])
        for row in rows
    }, key=lambda route: tuple(int(value) if value.isdigit() else value for value in route[:2]) + route[2:])
    for account_root_id, source_id, destination, destination_id_text, destination_name in routes:
            destination_id = int(destination_id_text)
            destination_rows = [row for row in rows if (
                row["account_root_id"] == account_root_id
                and row["source_id"] == source_id
                and row["destination"] == destination
                and row["destination_id"] == destination_id_text
            )]
            for start in range(0, len(destination_rows), args.batch_size):
                batch = destination_rows[start:start + args.batch_size]
                if not batch:
                    continue
                assert_current_batch(batch)
                batch_path = report.parent / (
                    f"batch_{source_id}_{destination}_{start // args.batch_size + 1:03d}.csv"
                )
                with batch_path.open("w", newline="", encoding="utf-8") as handle:
                    writer = csv.DictWriter(handle, fieldnames=list(batch[0]))
                    writer.writeheader()
                    writer.writerows(batch)
                subprocess.run(
                    [str(MOVER), str(batch_path), "--apply",
                     "--account-root", account_root_id, "--inbox", source_id,
                     "--destination-name", destination_name],
                    check=True,
                )
                wait_for_ack(batch, args.timeout, destination_id)
                moved += len(batch)
                print(f"Server acknowledged {moved}/{len(rows)} ({destination_name})", flush=True)
    blocked = remember_blocked_senders(rows)
    if blocked:
        print(f"Blocked {blocked} high-confidence advertising sender(s) from future inbox filing.")
    print("Done. No mail was permanently deleted.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, subprocess.CalledProcessError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
