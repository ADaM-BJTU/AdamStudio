import hashlib,json
def stable(*parts):
    return int.from_bytes(
        hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).digest()[:8],
        "big",
    )
