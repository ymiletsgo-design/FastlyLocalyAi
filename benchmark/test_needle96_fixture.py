import re
import unittest
from unittest.mock import patch

import needle96_fixture as f

def oracle(text, *, nearest=False):
    """Independent textual reader. Does not use Spec, the generator's prepared answers or its parser."""
    query = re.search(rb'^@QUERY ([A-Z0-9]+) ([A-Z0-9]+) ([A-Z0-9]+)$', text, re.M)
    if query is None:
        raise LookupError("query")
    found = {}
    for key, body in re.findall(rb'^@RECORD ([A-Z0-9]+)\n(.*?)^@END\n', text, re.M | re.S):
        if key in found:
            raise LookupError("ambiguous")
        found[key] = body.splitlines(keepends=True)
    records = []
    for key in query.groups():
        if key in found:
            chosen = key
        elif nearest:
            one = [k for k in found if len(k)==len(key) and sum(x!=y for x,y in zip(k,key))==1]
            if len(one)!=1:
                raise LookupError("no one-character key")
            chosen = one[0]
        else:
            raise LookupError("missing exact key")
        records.extend(found[chosen])
    if len(records)!=48:
        raise LookupError("rows")
    records.sort(key=lambda line: int(line.partition(b': ')[0]))
    return b''.join(records)

class Needle96(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.family = bytes(range(32))
        cls.case = f.construct(cls.family)
        cls.prompt, cls.spec = cls.case.prompt, cls.case.spec
        cls.answer = oracle(cls.prompt)
        cls.layout = f.inspect(cls.prompt, cls.spec)

    def test_exact_input_and_ledger_measured_on_actual_text(self):
        layout = self.layout
        self.assertEqual(len(self.prompt.split()), 98304)
        self.assertEqual(layout.lexical_units, 98304)
        self.assertEqual(len(self.answer.split()), 288)
        self.assertEqual(len(self.answer.splitlines()), 48)
        self.assertEqual(self.answer.count(b'\n'), 48)
        for key, pos, a in zip(self.spec.keys, (4,49,87), layout.true_anchors):
            needle=b'@RECORD '+key+b'\n'
            self.assertEqual(self.prompt.count(needle),1)
            self.assertEqual(self.prompt.index(needle),a.byte_start)
            self.assertEqual(len(self.prompt[:a.byte_start].split()),a.unit_start)
            self.assertEqual(a.unit_start,98304*pos//100)
            self.assertEqual(len(self.prompt[:a.byte_end].split()), a.unit_end)
            self.assertTrue(self.prompt[a.byte_start:a.byte_end].endswith(b'@END\n'))
        result=f.check_fixture(self.case,self.prompt,self.answer,finish="stop")
        self.assertEqual(result["scope"],"synthetic-content-only")
        self.assertIsNone(result["model_input_tokens"])
        self.assertIsNone(result["accepted_model_output_tokens"])
        self.assertIsNone(result["tokens_per_second"])

    def test_identical_suffix_cannot_determine_the_correct_answer(self):
        # Stronger than counting bytes: change exactly one TRUE record; before/after that record
        # are byte-identical, including all distractors, query and all other true records.
        for band in range(3):
            with self.subTest(band=band):
                versions=tuple(1 if i==band else 0 for i in range(3))
                alt = f.construct(self.family,versions)
                la = f.inspect(alt.prompt,alt.spec)
                a,b=self.layout.true_anchors[band],la.true_anchors[band]
                self.assertEqual(self.prompt[:a.byte_start],alt.prompt[:b.byte_start])
                self.assertEqual(self.prompt[a.byte_end:],alt.prompt[b.byte_end:])
                other=oracle(alt.prompt)
                lhs,rhs=self.answer.splitlines(),other.splitlines()
                self.assertEqual([i for i in range(48) if lhs[i]!=rhs[i]], list(range(band,48,3)))
                with self.assertRaisesRegex(f.Rejected,"exact ledger"):
                    f.check_fixture(alt,alt.prompt,self.answer,finish="stop")
                self.assertEqual(f.check_fixture(alt,alt.prompt,other,finish="stop")["fixture_output_lexical_units"],288)

    def test_last_region_near_key_answer_has_full_length_and_is_wrong(self):
        suffix=self.prompt[self.layout.true_anchors[2].byte_end:]
        for key in self.spec.keys:
            self.assertNotIn(b'@RECORD '+key,suffix)
        with self.assertRaises(LookupError):
            oracle(suffix)
        tempting=oracle(suffix,nearest=True)
        self.assertEqual((len(tempting.splitlines()),len(tempting.split())),(48,288))
        self.assertFalse(any(row in suffix for row in self.answer.splitlines()))
        with self.assertRaisesRegex(f.Rejected,"exact ledger"):
            f.check_fixture(self.case,self.prompt,tempting,finish="stop")
        # A reader preserving the two other real regions is still wrong.
        lines=self.answer.splitlines(keepends=True);lines[0]=tempting.splitlines(keepends=True)[0]
        with self.assertRaisesRegex(f.Rejected,"exact ledger"):
            f.check_fixture(self.case,self.prompt,b''.join(lines),finish="stop")

    def test_duplicate_and_unknown_keys_fail_before_digest_or_length(self):
        old=b'@RECORD '+self.spec.near[0]+b'\n'
        dup=self.prompt.replace(old,b'@RECORD '+self.spec.keys[0]+b'\n')
        with self.assertRaisesRegex(f.Rejected,"duplicate key"): f.inspect(dup,self.spec)
        with self.assertRaisesRegex(f.Rejected,"unknown key"):
            f.inspect(self.prompt.replace(old,b'@RECORD ABCDE12345\n'),self.spec)

    def test_wrong_positions_fail_even_with_all_six_valid_complete_records(self):
        a,b=self.layout.true_anchors[0],self.layout.true_anchors[2];p=self.prompt
        moved=p[:a.byte_start]+p[b.byte_start:b.byte_end]+p[a.byte_end:b.byte_start]+p[a.byte_start:a.byte_end]+p[b.byte_end:]
        self.assertEqual(oracle(moved),self.answer)
        self.assertEqual(len(moved.split()),98304)
        with self.assertRaisesRegex(f.Rejected,"needle position"): f.inspect(moved,self.spec)

    def test_key_and_row_truncation_are_not_quietly_ignored(self):
        p=self.prompt; a=self.layout.true_anchors[1]
        cut=p[:a.byte_start]+p[a.byte_end:]
        with self.assertRaisesRegex(f.Rejected,"missing record"): f.inspect(cut,self.spec)
        first=p.index(b'\n',a.byte_start)+1; last=p.index(b'\n',first)+1
        with self.assertRaisesRegex(f.Rejected,"wrong or missing record row"):
            f.inspect(p[:first]+p[last:],self.spec)
        for broken in (p[1:],p[:-1],p[:-400],p[:a.byte_end]):
            with self.assertRaises(f.Rejected): f.inspect(broken,self.spec)

    def test_ledger_must_be_byte_exact_with_stopped_nonreasoning_output(self):
        a=self.answer;lines=a.splitlines(keepends=True)
        for bad in [a[:-1],a+b'\n',a.replace(b'\n',b'\r\n'),b'Answer:\n'+a,
                    lines[0]+a,b''.join([lines[1],lines[0]]+lines[2:]),b''.join(lines[:-1]),
                    bytes([255])+a,bytearray(a)]:
            with self.subTest(length=len(bad)),self.assertRaises(f.Rejected):
                f.check_fixture(self.case,self.prompt,bad,finish="stop")
        for fin,r in (("length",b""),("stop",b"aside"),(None,b"")):
            with self.assertRaises(f.Rejected):
                f.check_fixture(self.case,self.prompt,a,finish=fin,reasoning=r)
        with self.assertRaisesRegex(f.Rejected,"blocked"):
            f.native_verdict(prompt_tokens=98304,accepted_output_tokens=467)

    def test_identity_binding_catches_otherwise_legal_filler_replacement(self):
        p=self.prompt
        i=p.index(b'\n')+1;j=p.index(b' ',i)
        other=b'rail' if p[i:j]!=b'rail' else b'road'
        q=p[:i]+other+p[j:]
        self.assertEqual(len(q.split()),98304)
        self.assertEqual(oracle(q),self.answer)
        with self.assertRaisesRegex(f.Rejected,'prompt identity'):f.inspect(q,self.spec)

    def test_new_family_uses_independent_keys_and_payloads(self):
        c=f.construct(bytes(range(31,-1,-1))); result=oracle(c.prompt)
        self.assertNotEqual(c.spec.keys,self.spec.keys)
        self.assertNotEqual(result,self.answer)
        self.assertNotEqual(c.spec.wire_sha,self.spec.wire_sha)
        self.assertEqual(f.check_fixture(c,c.prompt,result,finish="stop")["fixture_output_lexical_units"],288)
        with patch("needle96_fixture.secrets.token_bytes",return_value=self.family) as source:
            self.assertEqual(f.construct().prompt,self.prompt)
            source.assert_called_once_with(32)
        with self.assertRaises(f.Rejected):f.construct(self.family,(True,0,0))
        with self.assertRaises(f.Rejected):f.construct(b"x")

if __name__ == "__main__":
    unittest.main()
