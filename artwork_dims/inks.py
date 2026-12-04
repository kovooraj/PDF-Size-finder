"""Spot-ink swatches: the colour a designer sees for a Separation / DeviceN ink.

A spot ink's on-screen look is its alternate colour at 100% tint, worked out by the
colour space's tint transform function. Types 2 (exponential), 3 (stitching), 0
(sampled) and 4 (PostScript calculator) are evaluated here; anything else gives no
swatch (the UI then shows a striped dot).
"""
from __future__ import annotations

import math

import pikepdf

PROCESS = {"cyan": "c", "magenta": "m", "yellow": "y", "black": "k"}


def _n(o) -> float:
    try:
        return float(o)
    except Exception:
        return 0.0


def _name(o) -> str:
    s = str(o)
    return s[1:] if s.startswith("/") else s


def _hex(r: float, g: float, b: float) -> str:
    return "#" + "".join(f"{max(0, min(255, round(v))):02x}" for v in (r, g, b))


def cmyk_hex(c: float, m: float, y: float, k: float) -> str:
    """Screen preview of a process colour (no ICC; good enough for a swatch)."""
    return _hex(255 * (1 - c) * (1 - k), 255 * (1 - m) * (1 - k), 255 * (1 - y) * (1 - k))


def _lab_hex(L: float, a: float, b: float) -> str:
    fy = (L + 16) / 116
    fx, fz = fy + a / 500, fy - b / 200

    def f(t):
        return t ** 3 if t ** 3 > 0.008856 else (t - 16 / 116) / 7.787

    X, Y, Z = 0.9505 * f(fx), 1.0 * f(fy), 1.089 * f(fz)
    rgb = (3.2406 * X - 1.5372 * Y - 0.4986 * Z, -0.9689 * X + 1.8758 * Y + 0.0415 * Z, 0.0557 * X - 0.2040 * Y + 1.0570 * Z)

    def g(v):
        v = max(0.0, min(1.0, v))
        return 255 * (12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055)

    return _hex(*(g(v) for v in rgb))


def _alt_kind(alt) -> str:
    if isinstance(alt, pikepdf.Name):
        return _name(alt)
    if isinstance(alt, pikepdf.Array) and len(alt) > 0:
        fam = _name(alt[0])
        if fam == "ICCBased":
            try:
                return {1: "DeviceGray", 3: "DeviceRGB", 4: "DeviceCMYK"}.get(int(alt[1].get("/N", 3)), "")
            except Exception:
                return ""
        return fam
    return ""


def colour_hex(kind: str, v: list[float]) -> str | None:
    if kind == "DeviceCMYK" and len(v) >= 4:
        return cmyk_hex(*v[:4])
    if kind == "DeviceRGB" and len(v) >= 3:
        return _hex(v[0] * 255, v[1] * 255, v[2] * 255)
    if kind == "DeviceGray" and v:
        return _hex(v[0] * 255, v[0] * 255, v[0] * 255)
    if kind == "Lab" and len(v) >= 3:
        return _lab_hex(*v[:3])
    return None


# ---------------------------------------------------------------- PostScript calculator (type 4)

def _ps_tokens(src: str) -> list:
    out: list = []
    stack: list[list] = [out]
    for tok in src.replace("{", " { ").replace("}", " } ").split():
        if tok == "{":
            blk: list = []
            stack[-1].append(blk)
            stack.append(blk)
        elif tok == "}":
            stack.pop()
        else:
            try:
                stack[-1].append(float(tok))
            except ValueError:
                stack[-1].append(tok)
    return out[0] if len(out) == 1 and isinstance(out[0], list) else out


def _ps_run(prog: list, st: list) -> None:
    i = 0
    while i < len(prog):
        t = prog[i]
        if isinstance(t, (float, list)):
            # "{..} {..} ifelse" / "{..} if" take blocks off the stack
            st.append(t)
        elif t == "if":
            blk = st.pop(); cond = st.pop()
            if cond:
                _ps_run(blk, st)
        elif t == "ifelse":
            b2 = st.pop(); b1 = st.pop(); cond = st.pop()
            _ps_run(b1 if cond else b2, st)
        else:
            _ps_op(t, st)
        i += 1


_BIN = {
    "add": lambda a, b: a + b, "sub": lambda a, b: a - b, "mul": lambda a, b: a * b,
    "div": lambda a, b: a / b if b else 0.0, "max": max, "min": min,
    "exp": lambda a, b: a ** b if a >= 0 else 0.0, "atan": lambda a, b: math.degrees(math.atan2(a, b)) % 360,
    "idiv": lambda a, b: float(int(a / b)) if b else 0.0, "mod": lambda a, b: float(int(a) % int(b)) if int(b) else 0.0,
    "eq": lambda a, b: a == b, "ne": lambda a, b: a != b, "gt": lambda a, b: a > b, "ge": lambda a, b: a >= b,
    "lt": lambda a, b: a < b, "le": lambda a, b: a <= b,
    "and": lambda a, b: a and b, "or": lambda a, b: a or b, "xor": lambda a, b: bool(a) != bool(b),
}
_UN = {
    "neg": lambda a: -a, "abs": abs, "sqrt": lambda a: math.sqrt(max(a, 0)), "floor": lambda a: float(math.floor(a)),
    "ceiling": lambda a: float(math.ceil(a)), "round": lambda a: float(math.floor(a + 0.5)), "truncate": lambda a: float(int(a)),
    "cvr": float, "cvi": lambda a: float(int(a)), "ln": lambda a: math.log(a) if a > 0 else 0.0,
    "log": lambda a: math.log10(a) if a > 0 else 0.0, "sin": lambda a: math.sin(math.radians(a)),
    "cos": lambda a: math.cos(math.radians(a)), "not": lambda a: not a,
}


def _ps_op(t: str, st: list) -> None:
    if t == "dup": st.append(st[-1])
    elif t == "pop": st.pop()
    elif t == "exch": st[-1], st[-2] = st[-2], st[-1]
    elif t == "copy":
        n = int(st.pop()); st.extend(st[-n:] if n else [])
    elif t == "index": st.append(st[-1 - int(st.pop())])
    elif t == "roll":
        j = int(st.pop()); n = int(st.pop())
        if n:
            seg = st[-n:]; j %= n
            st[-n:] = seg[-j:] + seg[:-j] if j else seg
    elif t in _BIN:
        b = st.pop(); a = st.pop()
        st.append(_BIN[t](a, b))
    elif t in _UN:
        st.append(_UN[t](st.pop()))
    elif t == "true": st.append(True)
    elif t == "false": st.append(False)
    else:
        raise ValueError(t)


def eval_function(fn, inputs: list[float]) -> list[float] | None:
    """Evaluate a PDF function. None when the type isn't supported or the data is odd."""
    try:
        ft = int(fn.get("/FunctionType", -1))
        if ft == 2:
            c0 = [_n(v) for v in fn.get("/C0", [0.0])]
            c1 = [_n(v) for v in fn.get("/C1", [1.0])]
            e = _n(fn.get("/N", 1))
            x = max(0.0, inputs[0]) ** e
            return [a + x * (b - a) for a, b in zip(c0, c1)]
        if ft == 3:
            fns = list(fn.Functions)
            bounds = [_n(v) for v in fn.get("/Bounds", [])]
            dom = [_n(v) for v in fn.get("/Domain", [0, 1])]
            enc = [_n(v) for v in fn.get("/Encode", [])]
            x = inputs[0]
            k = sum(1 for b in bounds if x >= b)
            k = min(k, len(fns) - 1)
            lo = dom[0] if k == 0 else bounds[k - 1]
            hi = dom[1] if k == len(bounds) else bounds[k]
            e0, e1 = (enc[2 * k], enc[2 * k + 1]) if len(enc) >= 2 * k + 2 else (0.0, 1.0)
            t = e0 + (x - lo) * (e1 - e0) / (hi - lo) if hi != lo else e0
            return eval_function(fns[k], [t])
        if ft == 4:
            prog = _ps_tokens(bytes(fn.read_bytes()).decode("latin-1"))
            st: list = [float(v) for v in inputs]
            _ps_run(prog, st)
            n_out = len(fn.get("/Range", [])) // 2
            vals = [float(v) for v in st]
            return vals[-n_out:] if n_out else vals
        if ft == 0:
            size = [int(v) for v in fn.Size]
            bps = int(fn.BitsPerSample)
            rng = [_n(v) for v in fn.Range]
            n_out = len(rng) // 2
            data = bytes(fn.read_bytes())
            # sample index of the inputs clamped to the grid (nearest; good enough for 0 / 1 tints)
            dom = [_n(v) for v in fn.get("/Domain", [0, 1] * len(size))]
            idx, mul = 0, 1
            for d, x in enumerate(inputs):
                lo, hi = dom[2 * d], dom[2 * d + 1]
                pos = round((min(max(x, lo), hi) - lo) / (hi - lo) * (size[d] - 1)) if hi != lo else 0
                idx += pos * mul
                mul *= size[d]
            out = []
            for j in range(n_out):
                bit = (idx * n_out + j) * bps
                if bps % 8 == 0:
                    nb = bps // 8
                    raw = int.from_bytes(data[bit // 8: bit // 8 + nb], "big")
                else:
                    byte = data[bit // 8]
                    raw = (byte >> (8 - bps - bit % 8)) & ((1 << bps) - 1)
                out.append(rng[2 * j] + raw / ((1 << bps) - 1) * (rng[2 * j + 1] - rng[2 * j]))
            return out
    except Exception:
        return None
    return None


def swatches_of(cs) -> dict[str, str]:
    """{ink name: "#rrggbb"} for a Separation or DeviceN colour space array."""
    out: dict[str, str] = {}
    try:
        if not isinstance(cs, pikepdf.Array) or len(cs) < 4:
            return out
        fam = _name(cs[0])
        if fam == "Separation":
            name = _name(cs[1])
            kind = _alt_kind(cs[2])
            v = eval_function(cs[3], [1.0])
            h = colour_hex(kind, v) if v else None
            if h and name.lower() not in ("all", "none"):
                out[name] = h
        elif fam == "DeviceN":
            names = [_name(n) for n in cs[1]]
            attrs = cs[4] if len(cs) > 4 else None
            colorants = attrs.get("/Colorants") if attrs is not None else None
            kind = _alt_kind(cs[2])
            for i, n in enumerate(names):
                if n.lower() in PROCESS or n.lower() in ("all", "none"):
                    continue
                if colorants is not None and pikepdf.Name("/" + n) in colorants:
                    out.update(swatches_of(colorants[pikepdf.Name("/" + n)]))
                    continue
                v = eval_function(cs[3], [1.0 if j == i else 0.0 for j in range(len(names))])
                h = colour_hex(kind, v) if v else None
                if h:
                    out[n] = h
    except Exception:
        return out
    return out
