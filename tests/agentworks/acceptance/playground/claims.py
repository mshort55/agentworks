"""Conditional updates. Every writer presents the current assignment attempt."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from .github import API, automated, base, current_checks, gh, pulls, require

if TYPE_CHECKING:
    from argparse import Namespace

    from agentworks.contracts import JsonObject


SCENARIOS = ("guided-api", "guided-ui", "automated-api", "automated-ui")
SHARED = ("base", "setup", "notification")
STEPS = ("work", "publish", "submit", "setup", "mention")


def observation(args: Namespace, run: JsonObject, item: JsonObject) -> JsonObject:
    require(args.readback, "Supply fresh independent stop or service evidence privately.")
    value = json.loads(Path(args.readback).read_text())
    require(
        value["run"] == run["run"]
        and value["assignment"] == args.assignment
        and value["attempt"] == item["attempt"]
        and value["owner"] == item["owner"]
        and value["version"] == run["version"],
        "Evidence for another owner, attempt or checkpoint.",
    )
    return value


def stopped(value: JsonObject) -> None:
    require(
        value["result"] in ("stopped", "revoked")
        and value["verified_by"] != value["owner"]
        and value["verified_by"]
        and value["evidence"],
        "Prove the old session and descendants stopped or lost all write access.",
    )


def reconcile(
    run: JsonObject, name: str, item: JsonObject, proof: JsonObject, finish: bool
) -> None:
    """An independent reviewer reads LAB via Jira MCP. Never invoke Jira from a CLI."""
    result = pulls(run, item)
    if item.get("submission"):
        result.update(automated(run, name, item))
    require(
        proof["source"] == "Jira MCP" and proof["complete"] is True,
        "Read all matching LAB records through Jira MCP.",
    )
    rows = proof["issues"]
    require(len(rows) <= 1, "Ambiguous LAB matches. Do not retry.")
    reference = result.get("reference", item.get("reference"))
    if rows:
        (row,) = rows
        require(
            reference
            and row["reference"] == reference
            and row["scenario"] == name
            and row["run"] == run["run"]
            and row["project"] == "LAB"
            and row["title"].startswith("[agentworks Playground] ")
            and "agentworks-playground" in row["labels"]
            and re.fullmatch("LAB-[1-9][0-9]*", row["key"])
            and all(row["key"] == data.get("issue", row["key"]) for data in (result, item)),
            "Unowned LAB key, reference or markers. Stop edits.",
        )
        result["issue"] = row["key"]
    else:
        require(
            not (item.get("issue") or result.get("issue") or result.get("pr"))
            and proof.get("absence_verified") is True,
            "Cannot rule out the earlier issue write.",
        )
    for key in ("reference", "issue", "pr", "delivery"):
        if key in item and key in result:
            require(item[key] == result[key], "Service records changed. Stop and reconcile.")
    if result.get("pr"):
        require(
            result["head"] == item.get("publish", result["head"]), "Stale publication approval."
        )
    if finish:
        require(
            result.get("pr")
            and not result["draft"]
            and proof["verified_by"] != item["owner"]
            and proof["verified_by"]
            and proof["tested"] == proof["spec"] == proof["standards"] == result["head"]
            and proof["draft_observed"] is True,
            "Stale head or incomplete independent review.",
        )
        if name.startswith("automated-"):
            require(
                result.get("delivery")
                and proof["handoff"] == result["pr"] == result.get("handoff")
                and result.get("tested") == result["head"],
                "Verify the Jira handoff.",
            )
        else:
            require(item.get("publish") == result["head"], "Missing approval for tested commit.")
        current_checks(result["head"])
    if item.get("submission") and not result.get("delivery"):
        require(
            proof.get("absence_verified") is True and proof.get("request_absent") is True,
            "Verify the missing Actions request and receipt before retrying.",
        )
        item.pop("submission")
    item.update(result)
    item["state"] = (
        "verified"
        if finish
        else "monitor"
        if item.get("delivery")
        else "resumed"
        if rows
        else "absent"
    )


def update(args: Namespace, run: JsonObject) -> None:
    op, name = args.operation, args.assignment
    claims = run["assignments"]
    require(
        run["run"] == args.run_id and not run.get("released"), "Wrong or released Playground run."
    )
    lead = args.owner == run["lead"] and args.attempt == run["attempt"]
    if op == "recover" and name == "lead":
        previous = dict(owner=run["lead"], attempt=run["attempt"])
        stopped(observation(args, run, previous))
        run.update(lead=args.owner, attempt=uuid4().hex)
        return
    if op == "release":
        require(
            lead and claims and all(c["state"] in ("verified", "stopped") for c in claims.values()),
            "Record each outcome and confirm all writers stopped first.",
        )
        run["released"] = True
        return
    require(name in (*SHARED, *SCENARIOS), "Choose one assignment.")
    item = claims.get(name)
    if op == "assign":
        if run["only"]:
            require(
                name in ("base", run["only"])
                or (name == "setup" and run["only"].startswith("automated-")),
                "Outside the approved quick check.",
            )
        require(lead and not item and args.writer, "Current lead must reserve a free assignment.")
        if name != "base":
            require(claims["base"]["state"] == "verified", "Verify the run base first.")
        if name == "setup" and not run["only"]:
            require(
                claims["guided-api"]["state"] in ("started", "resumed", "verified"),
                "Start Guided API before Automated setup.",
            )
        if name in ("setup", "base"):
            require(args.writer == run["lead"], "Lead owns the base and setup.")
        if name == "notification" or name.startswith("automated-"):
            require(claims["setup"]["state"] == "verified", "Verify Automated setup first.")
        if name.endswith("-ui") and not (run["only"] and args.writer == run["lead"]):
            require(
                claims[name[:-2] + "api"]["state"] == "verified",
                "Independently verify the supervised API journey first.",
            )
        item = claims[name] = dict(owner=args.writer, attempt=uuid4().hex, state="reserved")
        if name in SCENARIOS:
            item.update(branch=f"change/{run['run']}/{name}")
            require(
                not gh(API + "/git/ref/heads/" + item["branch"], optional=True)
                and not pulls(run, item),
                "Unowned branch or PR. Use a new run.",
            )
            if name.startswith("guided-"):
                item.update(reference="agentworks-" + uuid4().hex)
        return
    require(item and item["state"] != "stopped", "Reserve the assignment first.")
    if op == "recover":
        require(
            lead and args.writer and args.subject == item["attempt"],
            "Lead must name the previous attempt.",
        )
        proof = observation(args, run, item)
        stopped(proof)
        if name in ("setup", "base"):
            require(args.writer == run["lead"], "Only the lead takes over shared setup or base.")
        if name in SCENARIOS:
            base(run)
            reconcile(run, name, item, proof, False)
        else:
            require(
                proof["services_reconciled"] is True, "Verify setup, base and notification history."
            )
        item.update(owner=args.writer, attempt=uuid4().hex)
        return
    if name != "base":
        base(run)
    if op == "decision":
        allowed = (
            ("work", "publish")
            if name.startswith("guided-")
            else ("submit",)
            if name.startswith("automated-")
            else ("mention",)
            if name == "notification"
            else ("setup",)
        )
        require(
            lead
            and args.subject == item["attempt"]
            and args.checkpoint in allowed
            and args.checkpoint not in item
            and args.revision
            and not item.get("delivery")
            and (args.checkpoint != "publish" or "work" in item),
            "Wrong, repeated or stale decision.",
        )
        require(
            re.fullmatch(
                "[0-9a-f]{40}" if args.checkpoint == "publish" else "[0-9a-f]{64}", args.revision
            ),
            "Bind approval to the exact revision.",
        )
        if args.checkpoint == "mention":
            require(
                item["state"] in ("reserved", "verified")
                and args.revision not in item.get("sent", []),
                "Reconcile the prior mention and require a new opt-in digest.",
            )
            item["state"] = "reserved"
        item[args.checkpoint] = args.revision
        return
    require(
        item["owner"] == args.owner and item["attempt"] == args.attempt, "Stale assignment owner."
    )
    if op == "stop":
        proof = observation(args, run, item)
        stopped(proof)
        require(
            proof["services_reconciled"] is True,
            "Reconcile all services and workflow progress first.",
        )
        item["state"] = "stopped"
    elif op == "guard":
        require(
            item["state"] != "verified"
            and args.checkpoint
            and item.get(args.checkpoint) == args.revision
            and args.revision
            and not item.get("delivery"),
            "No current decision or Automated owns writes.",
        )
        if args.checkpoint == "mention":
            item.setdefault("sent", []).append(item.pop("mention"))
        if args.checkpoint == "publish":
            found = pulls(run, item)
            require(
                not found or found["head"] == args.revision,
                "Stale draft. Reconcile before publishing.",
            )
        if args.checkpoint == "submit":
            require(
                not item.get("submission"),
                "Reconcile the prior submission. Never resubmit to take over.",
            )
            item.update(submission=args.revision)
        item.update(state="started")
    elif op == "prepare" and name == "base":
        base(run, setup=True)
        item["state"] = "verified"
    elif op in ("sync", "finish"):
        proof = observation(args, run, item)
        if name in SCENARIOS:
            require(
                item.get("work") or item.get("submission"), "Missing work or submission approval."
            )
            reconcile(run, name, item, proof, op == "finish")
        else:
            require(
                name in ("setup", "notification")
                and item["state"] == "started"
                and proof["services_reconciled"] is True
                and proof["verified_by"] != args.owner,
                "Independently verify setup or the test issue.",
            )
            item.update(state="verified")
    else:
        raise ValueError("Operation outside assignment scope.")
