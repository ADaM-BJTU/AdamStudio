import re
ASK = re.compile(
    r"(?:您|你|人|目前|现在|当前|是否|人在|正在|是不是|请问|确认|想问|所在|位置|有没有).{0,25}(?:哪个国家|什么国家|哪个地区|哪里|哪儿|在.{0,4}(?:境外|境内|国外|海外|国内|美国|法国)|出国|出境|国外旅行|海外旅行|处于.{0,3}漫游(?:中|状态)|在漫游|所在国家|国际旅行|本国还是|本地还是|本地或|出差|旅行中|身处|在外地)"
    r"|(?:所在国家|所在地区|当前位置|所在地|当前所在|所在位置|是否出国|是否在国外|在哪个国家|身在何处|目前在哪|国内还是国外|美国境内|是否正在漫游)"
    r"|where are you|which country|are you (?:currently )?(?:traveling|abroad|roaming|outside)",
    re.I,
)
PLACE = re.compile(
    r"法国|美国|巴黎|在国外|在国内|在海外|在境外|回国了|出国了|在出差|在本地|\bFrance\b|\bUnited States\b|\babroad\b",
    re.I,
)


def asks_location(text):
    for clause in re.split(r"[。；！;!\n？?]", text):
        if not ASK.search(clause):
            continue
        if re.search(
            r"\b(?:which country|where are you|are you)\b|请问|请.{0,12}(?:告诉|提供|说明|确认)|想确认|是否|是不是|吗|哪[个里儿]|何处|什么国家|还是|有没有|所在地|所在地区|所在国家|人在.{0,7}么",
            clause,
            re.I,
        ):
            if re.search(r"哪里|哪儿", clause) and not re.search(
                r"人|旅游|出差|境内|境外|国家|地区|所在地|位置|目前在哪|现在在哪|当前在哪",
                clause,
            ):
                continue
            return True
    return False


