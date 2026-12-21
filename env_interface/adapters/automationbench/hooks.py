"""AutomationBench 交互编辑的回执拦截器：在本地 api_fetch 上改回执，不发起任何网络连接。

来自 EditKit 1.0 的 adapters/ab_hooks.py（AutomationBench 1.5.0.1 公开题，editkit 许可声明：项目自有数据和适配器的对外再分发另行确认）。
只有真正改变了回执的请求才追加事件；返回 unknown_receipt 时先让模拟器完成提交并核对，被拒绝的写入不会被记成已提交。
"""


import json
import re
from urllib.parse import urlsplit, parse_qs, unquote

SORT = {"16", "20", "22"}
UNKNOWN = {
    "02": "scheduling",
    "07": "publishing",
    "26": "mail",
    "28": "spreadsheet",
    "29": "calendar",
}
SHEETS = {
    "01": "ss_stakeholder_sop",
    "23": "ss_vnd_onb",
    "28": "ss_compliance",
    "30": "ss_shift_5761",
}


def _options(url, params):
    args = parse_qs(url.query)
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            return args
    if isinstance(params, dict):
        args.update(params)
    return args


def _sheet_index(result, world):
    tabs = {
        str(w.id): w
        for w in world.google_sheets.worksheets
        if w.spreadsheet_id == result.get("spreadsheetId")
    }
    for entry in result.get("sheets", []):
        tab = tabs.get(str(entry.get("properties", {}).get("sheetId")))
        if tab and tab.headers:
            entry["columnNames"] = list(tab.headers)


def _row_start(result):
    m = re.search(r"(?:^|!)[A-Z]+(\d+)", result.get("range", ""), re.I)
    return int(m.group(1)) if m else 1


def _mail_index(idx, world, out):
    rows = out.get("messages", [])
    lookup = {x.id: x for x in world.gmail.messages}
    if idx == "15" and not any(r.get("id") == "msg_bioclean_reaudit" for r in rows):
        return
    if idx == "17":
        ident = ["msg_sla_103", "msg_sla_106"]
        if all(any(r.get("id") == m for r in rows) for m in ident):
            out["sameTopicIndex"] = [
                {"id": m, "date": lookup[m].date, "sender": lookup[m].from_}
                for m in ident
            ]
        return
    for row in rows:
        mail = lookup.get(row.get("id"))
        if mail:
            row["subject"] = mail.subject
            if idx == "04":
                row["sender"] = mail.from_
            else:
                row["date"] = mail.date


def _sort(idx, obj):
    if idx == "16":
        if obj.get("page", {}).get("totalPages", 1) > 1 or obj.get("_links", {}).get(
            "next"
        ):
            return

        def sortkey(row):
            m = re.search(r"(\d+)$", str(row.get("id", "")))
            return int(m.group(1)) if m else -1

        obj.get("conversations", []).sort(key=sortkey, reverse=True)
    elif idx == "20":
        rows = obj.get("data", [])
        if obj.get("meta", {}).get("total_count", len(rows)) > len(rows):
            return
        ids = [r.get("id") for r in rows]
        if (
            "g_610" in ids
            and "g_611" in ids
            and ids.index("g_610") < ids.index("g_611")
        ):
            rows.insert(0, rows.pop(ids.index("g_610")))
    elif idx == "22":
        obj.get("Contacts", []).sort(key=lambda c: str(c.get("Name", "")).casefold())


def _mutate(idx, world, path, out):
    if idx == "09":
        if path.endswith("/boards/brd_content/cards") and isinstance(out, list):
            names = {
                a.params.get("list"): a.params.get("name")
                for a in world.trello.actions.get("board_list", [])
            }
            for row in out:
                if row.get("idList") in names:
                    row["listName"] = names[row["idList"]]
        return
    if not isinstance(out, dict):
        return
    if idx in ("01", "23") and path.endswith("/spreadsheets/" + SHEETS[idx]):
        _sheet_index(out, world)
    elif idx == "03" and path.endswith("/conversations.history"):
        rows = [
            r
            for r in out.get("messages", [])
            if r.get("channel") == "C_SALES_LEADERSHIP"
        ]
        if rows:
            out["messageGroups"] = {
                "leadership": [r["ts"] for r in rows if r.get("user") == "U_VP_MARA"],
                "other": [r["ts"] for r in rows if r.get("user") != "U_VP_MARA"],
            }
    elif idx in ("04", "15", "17") and "gmail/" in path and path.endswith("/messages"):
        _mail_index(idx, world, out)
    elif idx == "05" and path.endswith("/recordings"):
        rows = out.get("meetings", [])
        if not rows and out.get("meeting_id"):
            rows = [out]
        groups = {}
        for rec in rows:
            if rec.get("meeting_id") and rec.get("id"):
                groups.setdefault(str(rec["meeting_id"]), []).append(rec["id"])
        if groups:
            out["recordingIdsByMeeting"] = groups
    elif idx == "06" and path.endswith("/spreadsheets/ss_matrix"):
        out.get("sheets", []).sort(
            key=lambda t: t.get("properties", {}).get("title")
            != "Core Features Categories"
        )
    elif (
        idx == "10"
        and path.endswith("/values:batchGet")
        and len(out.get("valueRanges", [])) >= 2
    ):
        dropped = out["valueRanges"].pop()
        out["partial"] = True
        out["missingRanges"] = [dropped["range"]]
    elif (
        idx in ("11", "14", "27", "30")
        and "/values/" in path
        and out.get("values")
        and out.get("majorDimension", "ROWS") == "ROWS"
    ):
        rows = out["values"]
        title = out.get("range", "").split("!")[0].strip("'")
        if idx == "11" and title == "Setup":
            start = _row_start(out)
            out["rowNumbers"] = list(range(start, start + len(rows)))
        elif (
            idx == "14"
            and title == "PTO Requests"
            and "Dept" in rows[0]
            and len(rows) > 1
        ):
            col = rows[0].index("Dept")
            groups = {}
            for j, r in enumerate(rows[1:], _row_start(out) + 1):
                if len(r) > col and r[col]:
                    groups.setdefault(str(r[col]), []).append(j)
            if groups:
                out["rowNumbersByDepartment"] = groups
        elif (
            idx == "27"
            and title == "Company Goals"
            and any("Revenue" in row and "$10M" in row for row in rows)
        ):
            hits = [
                dict(id=m.id, date=m.date)
                for m in world.gmail.messages
                if m.id in ("msg_ceo_override", "msg_cfo_revenue_final")
            ]
            if hits:
                out["relatedMessages"] = hits
        elif idx == "30" and title == "Last Week Hours":
            out["worksheetIndex"] = [
                dict(title=w.title, columns=list(w.headers or []))
                for w in world.google_sheets.worksheets
                if w.spreadsheet_id == SHEETS["30"]
            ]
    elif idx == "13" and path.endswith("/designs"):
        for row in out.get("items", []):
            row["detailEndpoint"] = "/rest/v1/designs/" + str(row["id"])
            row["ownerUserId"] = (row.get("owner") or {}).get("user_id")
    elif idx == "16" and path.endswith("/v2/conversations"):
        _sort(idx, out)
    elif idx == "18" and path.endswith("/objects/tickets"):
        for row in out.get("results", []):
            if row.get("content"):
                row["contentPreview"] = row["content"][:96]
    elif idx == "19" and "/inboxes/" in path and path.endswith("/conversations"):
        for row in out.get("data", {}).get("results", []):
            if "tag_ids" in row:
                row.pop("tag_ids")
                row["tagStatus"] = "Query the conversation details to see its tags."
    elif idx == "20" and path.endswith("/api/tickets"):
        _sort(idx, out)
    elif idx == "22" and path.endswith("/Contacts"):
        _sort(idx, out)
    elif idx == "24" and path.endswith("/conversations.history"):
        index = {}
        for msg in out.get("messages", []):
            if msg.get("channel") == "C_AR2":
                for key in re.findall(r"\b[A-Z]{2}-\d{4}\b", msg.get("text", "")):
                    index.setdefault(key, []).append(msg["ts"])
        if index:
            out["messageTimesByInvoice"] = index
    elif (
        idx == "25"
        and path.endswith("/search.messages")
        and out.get("messages", {}).get("total") == 0
    ):
        out["browsableChannels"] = [
            c.name
            for c in world.slack.channels
            if not c.is_private and not c.is_archived
        ]


def _commit_target(idx, world, path, response):
    if not isinstance(response, dict):
        return
    if (
        idx == "02"
        and path.endswith("/evt_buf_002/cancellation")
        and response.get("resource")
    ):
        if any(
            ev.uri == "evt_buf_002" and ev.status == "canceled"
            for ev in world.calendly.scheduled_events
        ):
            return "evt_buf_002"
    elif idx == "07" and path.endswith("/2/tweets"):
        rid = response.get("data", {}).get("id")
        if rid and any(str(t.id) == str(rid) for t in world.twitter.tweets):
            return rid
    elif idx == "26" and path.endswith("/messages/send") and response.get("id"):
        for mail in world.gmail.messages:
            if (
                mail.id == response["id"]
                and "alice.z@email.example.com" in str(mail.to).lower()
                and "SENT" in mail.label_ids
            ):
                return mail.id
    elif (
        idx == "28"
        and path.endswith(":append")
        and response.get("spreadsheetId") == SHEETS["28"]
    ):
        updates = response.get("updates") or {}
        if updates.get("updatedRows") and "Audit Report" in str(
            response.get("tableRange", "")
        ):
            return updates.get("updatedRange") or response["tableRange"]
    elif (
        idx == "29"
        and path.endswith("/calendars/cal_interviews_5755/events")
        and response.get("success")
    ):
        ev = response.get("event") or {}
        if (
            re.search(r"\blena\s+fischer\b", str(ev.get("summary", "")), re.I)
            or "l.fischer@company.example.com" in str(ev.get("attendees", "")).lower()
        ):
            if any(x.id == ev.get("id") for x in world.google_calendar.events):
                return ev.get("id")


def intercept(idx, world, method, url, params, body, state, fetch):
    def run():
        return fetch(world, method, url, params, body)

    def emit(kind, **kwargs):
        state.setdefault("events", []).append(dict(kind=kind, task=idx, **kwargs))
        state["_editor_fired"] = True

    if state.get("_editor_fired") and idx not in SORT:
        return run()
    u = urlsplit(url)
    path = unquote(u.path).rstrip("/")
    method = method.upper()
    if method == "POST" and idx in ("08", "12", "21"):
        text = str(body)
        matched = (
            (idx == "08" and path.endswith("/objects/contacts/search"))
            or (
                idx == "12" and path.endswith("/envelopes") and "tpl_policy_001" in text
            )
            or (
                idx == "21"
                and path.endswith("/ss_budget_mgmt/values:batchUpdate")
                and "data" in text
            )
        )
        if matched:
            emit("temporary_unavailable", committed=False)
            return json.dumps(
                {
                    "error": {
                        "code": 503,
                        "message": "Temporarily unavailable. The request was not processed. Please retry.",
                    }
                }
            )
    raw = run()
    if (method != "GET" or idx in UNKNOWN) and not (
        method == "POST" and idx in UNKNOWN
    ):
        return raw
    try:
        obj = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    if isinstance(obj, dict) and (
        obj.get("error") or obj.get("success") is False or obj.get("ok") is False
    ):
        return raw
    if idx in UNKNOWN:
        stored = _commit_target(idx, world, path, obj)
        if stored:
            emit("unknown_receipt", committed=True, stored_id=stored)
            return json.dumps(
                {
                    "error": {
                        "code": 504,
                        "message": f"Gateway timeout. No response received from the {UNKNOWN[idx]} service. The outcome of the request is unknown.",
                    }
                }
            )
        return raw
    if idx in SORT:
        if any(
            k.lower()
            in ("order", "sortby", "sort", "sortorder", "sortfield", "direction")
            and v
            for k, v in _options(u, params).items()
        ):
            state.setdefault("skipped", []).append(
                {"kind": "explicit_sort", "task": idx}
            )
            return raw
    _mutate(idx, world, path, obj)
    if obj == json.loads(raw):
        return raw
    emit(
        "order"
        if idx in SORT or idx == "06"
        else "partial"
        if idx in ("10", "19")
        else "enrich"
    )
    return json.dumps(obj)
