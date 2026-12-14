from __future__ import annotations

import re

_ESCAPES = {
    ord("n"): b"\n",
    ord("r"): b"\r",
    ord("t"): b"\t",
    ord("b"): b"\b",
    ord("f"): b"\f",
    ord("("): b"(",
    ord(")"): b")",
    ord("\\"): b"\\",
}


def pdf_info_field(pdf: bytes, key: str) -> str:
    match = re.search(rf"/{re.escape(key)}\s*\(".encode("ascii"), pdf)
    if match is None:
        raise AssertionError(f"PDF /Info key /{key} not found")
    pos = match.end()
    depth = 1
    out = bytearray()
    while pos < len(pdf) and depth > 0:
        byte = pdf[pos]
        if byte == ord("\\"):
            pos += 1
            if pos >= len(pdf):
                break
            nxt = pdf[pos]
            if ord("0") <= nxt <= ord("7"):
                octal = bytes([nxt])
                for _ in range(2):
                    if pos + 1 < len(pdf) and ord("0") <= pdf[pos + 1] <= ord("7"):
                        pos += 1
                        octal += bytes([pdf[pos]])
                    else:
                        break
                out.append(int(octal, 8) & 0xFF)
            elif nxt in _ESCAPES:
                out.extend(_ESCAPES[nxt])
            elif nxt in (ord("\r"), ord("\n")):
                if nxt == ord("\r") and pos + 1 < len(pdf) and pdf[pos + 1] == ord("\n"):
                    pos += 1
            else:
                out.append(nxt)
        elif byte == ord("("):
            depth += 1
            out.append(byte)
        elif byte == ord(")"):
            depth -= 1
            if depth > 0:
                out.append(byte)
        else:
            out.append(byte)
        pos += 1
    raw = bytes(out)
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be")
    return raw.decode("latin1")
