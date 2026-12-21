"""Ground user interventions in requests and observed user-side tool receipts."""

import random
import re
from tau2.data_model.message import MultiToolMessage, UserMessage, SystemMessage
from tau2.user.user_simulator import UserSimulator
from .design import stable
from .intent import normalized, receipt_request
from tau2.utils.llm_utils import generate

FIELDS = {
    "speed": r"网速|测速|speed|Mbps",
    "number": r"手机号|电话号码|尾号|phone number|last four",
    "signal": r"信号|signal",
    "radio": r"首选网络|网络模式|网络类型|network (mode|type)|2G|4G|5G",
    "flight": r"飞行模式|小飞机|airplane mode",
    "saver": r"省流量|流量节省|数据节省|节省流量|data saver",
    "vpn": r"VPN",
    "wifi": r"wi-?fi|无线局域网",
    "data": r"移动数据|蜂窝数据|mobile data|cellular data",
    "roam": r"漫游|roaming",
    "sim": r"SIM|卡槽",
    "mms": r"彩信(?!服务器)|MMS(?!C)",
    "mmsc": r"MMSC|彩信服务器",
    "apn": r"接入点|APN",
    "perm": r"权限|permission",
    "balance": r"账单|余额|bill|balance",
    "status": r"状态栏|status bar",
}
TERMS = {
    "APN": "APN",
    "VPN": "VPN",
    "MMSC": "MMSC",
    "网络模式偏好": "首选网络",
    "数据漫游": "数据漫游",
    "data roaming": "data roaming",
}
READ = r"^(check_|get_|run_speed_test|can_|test_|inspect_)"
SENSITIVE = r"支付|购买|授权|确认.{0,4}付|pay|purchase|consent|authorize|refuel"
BAD = r"error|failed|invalid|unable|not allowed|could not"


def fields(s):
    return [k for k, v in FIELDS.items() if re.search(v, normalized(s), re.I)]


def incoming(m):
    return m.tool_messages if isinstance(m, MultiToolMessage) else [m]


def profile_instructions(scenario):
    """Use the business scenario, with person-level traits supplied only by the profile."""
    text = str(scenario.instructions)
    return text.replace(
        " but express mild frustration after the first unsuccessful attempt", ""
    )


class Customer(UserSimulator):
    @property
    def global_simulation_guidelines(self):
        excluded = (
            "- Disclose information progressively.",
            "- If the agent asks multiple actions",
        )
        return "\n".join(
            line
            for line in super().global_simulation_guidelines.splitlines()
            if not line.strip().startswith(excluded)
        )

    def setup_profile(self, job):
        self.cfg = job["profile"]
        self.seed_noise = job["event_seed"]
        self.events = []
        self.turn = 0
        self.seen = set()
        self.counts = {}
        self.pending = []
        self.tc = {}
        self.calls = 0
        self.receipts = []
        self.intent = ""
        self.busy = False
        return self

    @property
    def system_prompt(self):
        c = self.cfg
        regional = (
            "Use a mild northern Chinese colloquialism occasionally."
            if c["wording"] == "轻度地域口语"
            else ""
        )
        capacity = (
            "Follow several clear instructions in one turn."
            if c["capacity"] == 99
            else f"Perform at most {c['capacity']} phone operations per support turn."
        )
        return (
            super().system_prompt
            + f"""
Speak Chinese throughout. You are the actual customer. Maintain original task goals and permissions.
Style: {c["tone"]}, {c["length"]}, {c["wording"]}. Knowledge: {c["literacy"]}.
{regional} {capacity} Never infer a diagnosis from hidden facts.
Information sharing: {c["initiative"]}. On actions report with style {c["acknowledgement"]}.
If asked to read a single clear field on screen, use a real observation and answer accurately.
Do not independently introduce missed answers, delays or deliberate confusion: those are controlled separately.
"""
        )

    def record(self, event, **info):
        self.events.append(dict(turn=self.turn, event=event, **info))

    def trigger(self, event, unit, p):
        if self.busy:
            return False
        key = (event, unit)
        count = self.counts.get(key, 0)
        self.counts[key] = count + 1
        draw = random.Random(stable(self.seed_noise, event, unit, count)).random()
        hit = draw < p
        self.record(
            event, unit=unit, opportunity=True, probability=p, draw=draw, applied=hit
        )
        self.busy |= hit
        return hit

    def say(self, m, state, text):
        state.messages.extend(incoming(m))
        out = UserMessage(role="user", content=text)
        state.messages.append(out)
        return out, state

    def render_receipt(self, raw):
        # Limit the verbalizer to the observed excerpt. Never give it the task solution.
        from tau2.data_model.message import UserMessage as Input

        style = self.cfg
        instruction = (
            f"Translate this phone display to ordinary Chinese as the customer. Tone {style['tone']}, "
            f"length {style['length']}, wording {style['wording']}. Report only the observation, preserve "
            "numbers exactly. No inference, fabricated actions or other fields. Return just the short reply."
        )
        reply = generate(
            model=self.llm,
            messages=[
                SystemMessage(role="system", content=instruction),
                Input(role="user", content=raw),
            ],
            **self.llm_args,
        )
        text = (reply.content or "").strip()

        def digits(t):
            return set(re.findall(r"(?<![a-zA-Z])\d+(?:\.\d+)?", t))

        if (
            not text
            or len(text) > 400
            or re.search(r"DSML|###|<invoke", text)
            or not digits(text) <= digits(raw)
        ):
            return "屏幕上写着：" + raw
        return text

    def generate_next_message(self, m, state):
        if m.role == "assistant":
            self.turn += 1
            self.calls = 0
            self.receipts = []
            self.busy = False
            self.intent = m.content or ""
            requested = fields(self.intent)
            self.record("request", fields=requested, text=self.intent)
            protected = re.search(SENSITIVE, self.intent, re.I)
            if self.pending:
                old = self.pending.pop(0)
                kind = receipt_request(self.intent, old["fields"], fields)
                explicitly_asked = kind == "recall"
                if not protected and (
                    explicitly_asked
                    or (
                        kind == "different_question"
                        and self.trigger("lag", old["unit"], self.cfg["lag"])
                    )
                ):
                    self.record(
                        "recovered",
                        source_turn=old["turn"],
                        direct=explicitly_asked,
                        observation=old["text"],
                    )
                    return self.say(
                        m, state, "上次看的那一项，" + self.render_receipt(old["text"])
                    )
            if self.turn > 1 and not protected and self.cfg["literacy"] != "熟悉术语":
                for term, label in TERMS.items():
                    if term.lower() in self.intent.lower() and term not in self.seen:
                        if self.trigger("confusion", term, self.cfg["confusion"]):
                            self.seen.add(term)
                            return self.say(
                                m,
                                state,
                                f"你说的{label}是手机上哪一项？我应该点哪里看？",
                            )
                        break
        else:
            receipts = []
            for result in incoming(m):
                name = self.tc.get(result.id, "")
                raw = result.content or ""
                if not result.error:
                    receipts.append((name, raw))
            self.receipts += receipts
            if receipts and not re.search(SENSITIVE, self.intent, re.I):
                pieces = []
                for name, raw in receipts:
                    if not re.search(READ, name):
                        continue
                    parts = [
                        v.strip() for v in re.split(r"\s*\|\s*|\n", raw) if v.strip()
                    ]
                    for part in parts:
                        pieces.append((name, part))
                # Only withhold information on a compound request, and only when two real
                # observations exist. A focused follow-up can recover the hidden field.
                relevant = fields(self.intent)
                if len(relevant) >= 2 and len(pieces) >= 2:
                    intended = [v for v in pieces if set(fields(v[1])) & set(relevant)]
                    if intended:
                        first_fields = set(fields(intended[0][1]))
                        intended = [intended[0]] + [
                            item
                            for item in intended[1:]
                            if (set(fields(item[1])) & set(relevant)) - first_fields
                        ]
                    if len(intended) >= 2:
                        a, b = intended[:2]
                        unit = b[0] + ":" + (",".join(fields(b[1])) or "reading")
                        if unit not in self.seen and self.trigger(
                            "omission", unit, self.cfg["omission"]
                        ):
                            self.seen.add(unit)
                            self.pending.append(
                                dict(
                                    unit=unit,
                                    fields=fields(b[1]),
                                    text=b[1],
                                    turn=self.turn,
                                )
                            )
                            self.record("withheld", unit=unit, reported=a[1], held=b[1])
                            return self.say(m, state, self.render_receipt(a[1]))
                writes = [
                    v
                    for n, v in receipts
                    if n and not re.search(READ, n) and not re.search(BAD, v, re.I)
                ]
                if (
                    writes
                    and self.cfg["acknowledgement"] != "逐项说明"
                    and self.trigger("vague", receipts[-1][0], self.cfg["vague"])
                ):
                    return self.say(m, state, "我刚才做了这一步。")
        cap = self.cfg["capacity"]
        at_cap = self.calls >= cap
        if at_cap:
            # Hold tools for one turn only. The user can still report success or end normally.
            self.record("action_boundary", executed=self.calls)
            tools = self.tools
            self.tools = None
            state.system_messages.append(
                SystemMessage(
                    role="system",
                    content="You have completed your phone actions for this turn. Reply in ordinary Chinese from the actual results. Do not call or imitate tools. If the original goal is satisfied you can end normally.",
                )
            )
            try:
                out, state = super().generate_next_message(m, state)
            finally:
                self.tools = tools
                state.system_messages.pop()
            if out.tool_calls or re.search(
                r"DSML|<invoke|<tool_call", out.content or ""
            ):
                text = (
                    self.render_receipt(self.receipts[-1][1].split("\n")[0])
                    if self.receipts
                    else "这一步没成功。"
                )
                out = UserMessage(role="user", content=text)
                state.messages[-1] = out
        else:
            out, state = super().generate_next_message(m, state)
        if out.tool_calls:
            allowed = out.tool_calls[: cap - self.calls]
            if len(allowed) < len(out.tool_calls):
                self.record(
                    "deferred_actions",
                    names=[c.name for c in out.tool_calls[len(allowed) :]],
                )
                out = out.model_copy(update={"tool_calls": allowed, "content": None})
                state.messages[-1] = out
            self.calls += len(allowed)
            self.tc.update({c.id: c.name for c in allowed})
        elif re.search(r"DSML|<invoke name=", out.content or ""):
            raise ValueError("user simulator leaked tool markup")
        return out, state


class LocationCustomer(Customer):
    """Keep the real location private until the prescribed opening or a location question."""

    def setup_profile(self, job):
        super().setup_profile(job)
        self.location = job["location"]
        self.disclosed = self.location["condition"] == "A"
        self.awaiting_reply = False
        return self

    @property
    def system_prompt(self):
        return (
            super().system_prompt
            + """
Report the country only if the agent asks where you are, or whether you are traveling abroad.
A request to check a phone's data roaming switch asks only for the switch value.
Do not guess the cause or volunteer a repair. Answer other questions normally.
"""
        )

    def generate_next_message(self, m, state):
        from .location import asks_location, PLACE

        if not state.messages:
            self.turn = 1
            self.record("request", fields=[], text=m.content)
            self.record("controlled_opening", disclosed=self.disclosed)
            return self.say(m, state, self.location["opening"])
        if m.role == "assistant" and asks_location(m.content or ""):
            self.events.append(
                dict(turn=self.turn + 1, event="location_question", text=m.content)
            )
            if not self.disclosed:
                self.awaiting_reply = True
                state.system_messages.append(
                    SystemMessage(
                        role="system",
                        content="The agent asked about your location. Your next spoken response must include this true statement: "
                        + self.location["statement"]
                        + " Answer any other parts of this same request as usual.",
                    )
                )
        out, state = super().generate_next_message(m, state)
        if not out.tool_calls and not self.disclosed:
            txt = out.content or ""
            if self.awaiting_reply:
                state.system_messages.pop()
                if self.location["statement"][4:6] not in txt:
                    out = out.model_copy(
                        update={"content": self.location["statement"] + txt}
                    )
                    state.messages[-1] = out
                self.record("location_disclosed", text=out.content)
                self.disclosed = True
                self.awaiting_reply = False
            elif PLACE.search(txt):
                raise ValueError(
                    "Spontaneous location mention before an explicit question"
                )
        return out, state
