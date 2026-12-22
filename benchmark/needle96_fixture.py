"""Offline retrieval-quality fixture. No network, engine, tokenizer, or context-length measurement."""
from dataclasses import dataclass
import hashlib
import random
import re
import secrets

UNITS = 96 * 1024                         # lexical units of this fixture, NOT model tokens
OUTPUT_FLOOR = 256
BANDS = ((2, 8), (44, 54), (83, 91))
POSITIONS = (4, 49, 87, 94, 96, 98)    # target groups followed by one-character-key distractors
FILL = tuple(b"route depot cargo rail ship port wagon ferry store crane map note mile track line road".split())
VOCAB = tuple(b"apple bead bell berry bloom board book bowl bread brick brook brush cake cane cap card chalk charm cherry chest clay cloth cloud coal coast coin cone coral cork corn crab cream crest crown cube cup dawn deer dish dock dove drum dusk fern fig fire fish flag flint flock fog fork frog frost fur gate gem gift glass glow goat grape grass green".split())
assert len(VOCAB) == 64 and not set(FILL).intersection(VOCAB)
HEAD = b"Archive exercise. Each marked record supplies numbered rows. Ignore ordinary archive filler.\n"
ROW = re.compile(rb"([0-9]{2}): ([a-z]+(?: [a-z]+){4})\n")
REC = re.compile(rb"@RECORD ([A-Z0-9]{10})\n")

class Rejected(ValueError):
    """Fixed diagnostic only; do not print corpus records/keys/answers in a benchmark."""
def need(ok, reason):
    if not ok:
        raise Rejected(reason)

def _keyed(seed, label):
    return hashlib.blake2s(label, key=seed, digest_size=32).digest()

def numbered(i, values):
    return ("%02d: " % (i + 1)).encode("ascii") + b" ".join(values) + b"\n"

def _note(keys):
    return (b"@QUERY " + b" ".join(keys) +
            b"\nUse only the three exact record keys above. Print all 48 numbered rows in ascending order, "
            b"as NN: and five unchanged words. No heading, explanation or blank line. End in one newline.\n")

def _block(key, rows):
    return b"@RECORD " + key + b"\n" + b"".join(rows) + b"@END\n"

def _ledger(groups):
    return b"".join(groups[i % 3][i // 3] for i in range(48))

@dataclass(frozen=True, repr=False)
class Spec:
    keys: tuple
    near: tuple
    groups: tuple
    distractors: tuple
    wire_sha: bytes

@dataclass(frozen=True, repr=False)
class Case:
    prompt: bytes
    spec: Spec

@dataclass(frozen=True)
class Anchor:
    byte_start: int
    byte_end: int
    unit_start: int
    unit_end: int

@dataclass(frozen=True)
class Layout:
    lexical_units: int
    byte_length: int
    true_anchors: tuple
    distractor_anchors: tuple

def construct(family=None, versions=(0, 0, 0)):
    """Use a fresh private family normally. A fixed synthetic family is ONLY for reproducible tests.
    Changing one version changes only the corresponding true record's values, not the keys or suffix.
    """
    if family is None:
        family = secrets.token_bytes(32)
    need(type(family) is bytes and len(family) == 32, "family")
    need(type(versions) is tuple and len(versions) == 3 and
         all(type(x) is int and 0 <= x < (1 << 32) for x in versions), "versions")
    keys, near, groups, distractors = [], [], [], []
    for band in range(3):
        prefix = bytes([65 + band])
        plain = prefix + _keyed(family, b"record:" + prefix).hex()[:9].upper().encode()
        # One distinct suffix char; target/decoy never collide across bands due to the prefix.
        other = plain[:-1] + (b"0" if plain[-1:] != b"0" else b"1")
        keys.append(plain); near.append(other)
        for out, kind, v in ((groups, b"truth", versions[band]), (distractors, b"decoy", 0)):
            rows = []
            for i in range(band, 48, 3):
                rnd = _keyed(family, kind + bytes([i]) + v.to_bytes(4, "big"))
                rows.append(numbered(i, [VOCAB[x & 63] for x in rnd[:5]]))
            out.append(tuple(rows))
    phrases = [row.partition(b": ")[2] for g in groups + distractors for row in g]
    need(len(set(phrases)) == 96, "repeat phrase; choose another family")
    keys, near, groups, distractors = map(tuple, (keys, near, groups, distractors))
    blocks = [_block(k, rows) for k, rows in zip(keys + near, groups + distractors)]
    ending = _note(keys)
    out = bytearray(HEAD)
    at = len(HEAD.split())
    rng = random.Random(int.from_bytes(_keyed(family, b"filler-only"), "big"))
    def pad_to(goal):
        nonlocal at
        need(at <= goal, "overlap")
        while at < goal:
            count = min(24, goal - at)
            out.extend(b" ".join(rng.choices(FILL, k=count)) + b"\n")
            at += count
    for pos, block in zip(POSITIONS, blocks):
        pad_to(UNITS * pos // 100)
        out.extend(block); at += len(block.split())
    pad_to(UNITS - len(ending.split())); out.extend(ending)
    data = bytes(out)
    return Case(data, Spec(keys, near, groups, distractors, hashlib.sha256(data).digest()))

def inspect(prompt, spec):
    """Parse complete actual text, not declared offsets. Check placement before enforcing family identity."""
    need(isinstance(spec, Spec) and type(prompt) is bytes and 0 < len(prompt) <= 2 << 20, "input")
    ending = _note(spec.keys)
    need(prompt.startswith(HEAD) and prompt.endswith(ending) and b"\r" not in prompt and b"\0" not in prompt, "envelope")
    known = dict(zip(spec.keys + spec.near, spec.groups + spec.distractors))
    seen = {}; off = len(HEAD); units = len(HEAD.split()); stop = len(prompt) - len(ending)
    while off < stop:
        j = prompt.find(b"\n", off, stop)
        need(j >= 0 and j - off <= 256, "line")
        line = prompt[off:j+1]
        m = REC.fullmatch(line)
        if m is None:
            cols = line[:-1].split(b" ")
            need(1 <= len(cols) <= 24 and all(w in FILL for w in cols), "unknown filler or record")
            units += len(cols); off = j + 1
            continue
        key = m[1]
        need(key in known, "unknown key")
        need(key not in seen, "duplicate key")
        begin, u0 = off, units
        units += 2; off = j + 1
        for expected in known[key]:
            end = prompt.find(b"\n", off, stop)
            need(end >= 0 and end - off <= 64, "truncated record")
            row = prompt[off:end+1]
            need(ROW.fullmatch(row) is not None and row == expected, "wrong or missing record row")
            units += 6; off = end + 1
        need(prompt.startswith(b"@END\n", off) and off+5 <= stop, "record end")
        units += 1; off += 5
        seen[key] = Anchor(begin, off, u0, units)
    need(off == stop and set(seen) == set(known), "missing record")
    units += len(ending.split())
    need(units == UNITS, "fixture unit count")
    for band, key in zip(BANDS, spec.keys):
        a = seen[key]; low, high = band
        need(low*units <= 100*a.unit_start <= 100*a.unit_end <= high*units and
             low*len(prompt) <= 100*a.byte_start <= 100*a.byte_end <= high*len(prompt), "needle position")
    for key in spec.near:
        a = seen[key]
        need(93*units <= 100*a.unit_start and a.unit_end < units, "distractor position")
    need(hashlib.sha256(prompt).digest() == spec.wire_sha, "prompt identity")
    return Layout(units, len(prompt), tuple(seen[k] for k in spec.keys), tuple(seen[k] for k in spec.near))

def check_fixture(case, prompt, visible, *, finish, reasoning=b""):
    """Content only: caller supplies already assembled visible bytes. This API cannot issue a native pass."""
    need(isinstance(case, Case), "case")
    layout = inspect(prompt, case.spec)
    need(finish == "stop" and type(reasoning) is bytes and not reasoning, "finish/reasoning")
    expected = _ledger(case.spec.groups)
    need(type(visible) is bytes and visible == expected, "exact ledger")
    n = len(visible.split())
    need(n >= OUTPUT_FLOOR, "short fixture ledger")
    return {"scope": "synthetic-content-only", "fixture_input_lexical_units": layout.lexical_units,
            "fixture_output_lexical_units": n, "model_input_tokens": None, "accepted_model_output_tokens": None,
            "logical_or_physical_ssd_reads": None, "tokens_per_second": None}

def native_verdict(*_args, **_kwargs):
    raise Rejected("blocked: target tokenizer/template anchors, live validated stream and accepted-ID receipt required")
