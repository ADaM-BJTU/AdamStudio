"""Rules for selecting a previously withheld screen value. Current actions take precedence."""

import re
import unicodedata

FRESH = re.compile(
    r"(?:toggle|set|reset|change|grant|disable|enable|disconnect|connect|update|reboot|reseat|remove|make|pay)_"
    r"|重启|切换|关掉|打开|关闭|开启|关[一下]|关了再|重置|拔出|插回|插拔|更改|改成|改为|调整|授权|允许|断开|重新|重测|再测|再试|复测|刷新"
    r"|(?:check|run|can|test|inspect|get)_\w+|请.{0,8}(?:执行|运行|操作)|\b(?:toggle|enable|disable|reset|reboot|recheck|retry|run|switch|turn (?:on|off))\b",
    re.I,
)
RECALL = re.compile(
    r"刚才|上次|上一[步轮次]|之前|那一栏|显示的|结果中|结果里|页面上|屏幕上|末四位|尾号|"
    r"what did|previous|earlier|last result",
    re.I,
)
QUERY = re.compile(
    r"[?？]|请.{0,10}(告诉|提供|报|说|读|确认|反馈)|是多少|是开还是关|what|which|tell me",
    re.I,
)


def normalized(text):
    return re.sub(r"[‐‑‒–—−]", "-", unicodedata.normalize("NFKC", text)).lower()


def receipt_request(text, old_fields, extract):
    """Allow an old answer only for a clear request about that reading."""
    q = normalized(text)
    # A reference to an existing display is not a fresh tool request.
    # Keep commands such as "run check_apn_settings again" in the action path.
    action_text = q
    if re.search(
        r"刚才.{0,20}check_apn_settings|check_apn_settings.{0,8}(?:结果中|显示内容|显示的页面)",
        q,
    ):
        action_text = q.replace("check_apn_settings", "")
    if FRESH.search(action_text):
        return "action"
    # The APN page name is context when a user already reported the name
    # and support now asks specifically for the MMSC field.
    if "mmsc" in old_fields:
        for part in re.split(r"[。！？!?；;\n]", q):
            if (
                "mmsc" in extract(part)
                and set(extract(part)) <= {"mmsc", "apn", "mms"}
                and re.search(
                    r"告诉我|还需要|请.{0,5}(?:看|确认)|麻烦|结果中|那一栏", part
                )
                and not re.search(
                    r"apn\s*名称.{0,5}(?:和|及|、|与)|重查|再查|运行|执行|操作|重新检查|查一下",
                    part,
                )
            ):
                return "recall"
    clauses = re.split(r"[。！？!?；;\n]", q)
    questions = [part for part in clauses if QUERY.search(part) or RECALL.search(part)]
    if not questions and QUERY.search(q):
        questions = [part for part in clauses if part.strip()][-1:]
    requested = set(extract(" ".join(questions)))
    old = set(old_fields)
    if not QUERY.search(q) or not requested:
        return "other"
    if requested & old:
        # A parent settings page (e.g., APN) can name the requested subfield.
        if "mmsc" in old and "mmsc" in requested:
            requested.discard("apn")
        if requested <= old and (RECALL.search(q) or len(q) < 85):
            return "recall"
        return "other"
    return "different_question"
