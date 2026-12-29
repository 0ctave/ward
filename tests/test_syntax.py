"""Python 3.10 and 3.11 (Ubuntu 22.04, Debian 12) cannot parse everything newer versions can."""
import tokenize
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipUnless(hasattr(tokenize, "FSTRING_START"), "before 3.12 the import itself fails")
class OldPython(unittest.TestCase):
    def test_no_quote_reuse_inside_fstrings(self):
        """f"{"x"}" is a SyntaxError before 3.12, and one in health.py stops the whole app from starting."""
        for f in sorted([*(ROOT / "ward").rglob("*.py"), *(ROOT / "tools").glob("*.py")]):
            open_, bad = [], []
            with tokenize.open(f) as fh:
                for t in tokenize.generate_tokens(fh.readline):
                    if t.type in (tokenize.STRING, tokenize.FSTRING_START):
                        q = t.string[-3:] if t.type == tokenize.STRING and t.string.endswith(('"""', "'''")) else t.string.lstrip("rRbBfFuU")
                        q = q[:3] if q[:3] in ('"""', "'''") else q[:1]
                        if q in open_:
                            bad.append(t.start[0])
                        if t.type == tokenize.FSTRING_START:
                            open_.append(q)
                    elif t.type == tokenize.FSTRING_END:
                        open_.pop()
            self.assertEqual(bad, [], f"{f.relative_to(ROOT)}: the same quote is used again inside an f-string")


if __name__ == "__main__":
    unittest.main()
